"""Mock-based checks for database integrity behavior in request handlers.

These tests verify SQL scoping and transaction-control calls. They do not
claim to prove persisted PostgreSQL rollback behavior; no database is accessed.
"""

import asyncio
from datetime import date
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, UploadFile
from starlette.requests import Request

import main


def _upload(filename, content):
    return UploadFile(filename=filename, file=BytesIO(content))


def test_invalid_csv_upload_does_not_delete_existing_transactions():
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    csv_content = (
        b"date,description,amount\n"
        b"not-a-date,Coffee,5.00\n"
        b"2026-01-02,Groceries,not-an-amount\n"
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.upload_file(17, _upload("invalid.csv", csv_content), (conn, cur)))

    assert error.value.status_code == 422
    assert not any(
        "DELETE FROM TRANSACTIONS" in " ".join(str(arg) for arg in call.args).upper()
        for call in cur.execute.call_args_list
    )
    conn.commit.assert_not_called()


def test_mixed_valid_and_invalid_csv_rejects_without_replacement(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    bulk_calls = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda cursor, sql, records, page_size: bulk_calls.append(list(records)),
    )
    csv_content = (
        b"date,description,amount\n"
        b"2026-01-01,Coffee,-5.00\n"
        b"not-a-date,Invalid transaction,-7.00\n"
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.upload_file(17, _upload("mixed.csv", csv_content), (conn, cur)))

    assert error.value.status_code == 422
    assert "1 transaction row(s) remain invalid" in error.value.detail
    assert not any("DELETE FROM TRANSACTIONS" in str(call.args[0]).upper() for call in cur.execute.call_args_list)
    assert bulk_calls == []
    conn.commit.assert_not_called()


def test_csv_with_duplicate_normalized_headers_is_rejected_without_mutation():
    conn = MagicMock()
    cur = MagicMock()
    csv_content = (
        b"date,Date,description,amount\n"
        b"2026-01-01,2026-01-02,Coffee,-5.00\n"
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.upload_file(17, _upload("duplicate-headers.csv", csv_content), (conn, cur)))

    assert error.value.status_code == 400
    assert "duplicate column names" in error.value.detail.lower()
    assert not any(
        "DELETE FROM TRANSACTIONS" in " ".join(str(arg) for arg in call.args).upper()
        or "INSERT INTO TRANSACTIONS" in " ".join(str(arg) for arg in call.args).upper()
        for call in cur.execute.call_args_list
    )
    conn.commit.assert_not_called()


def test_valid_csv_upload_bulk_replaces_transactions_and_commits(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    bulk_calls = []

    def fake_execute_values(cursor, sql, records, page_size):
        bulk_calls.append((cursor, sql, list(records), page_size))

    monkeypatch.setattr(main, "execute_values", fake_execute_values)
    csv_content = b"Date,Description,Amount\n2026-01-01,Cafe Latte,-5.00\n"

    result = asyncio.run(
        main.upload_file(
            17,
            _upload("valid.csv", csv_content),
            (conn, cur),
            mode="replace",
            confirm_replace=True,
            confirm_inr=True,
            coverage_start="2026-01-01",
            coverage_end="2026-01-31",
        )
    )

    assert result["status"] == "success"
    assert result["rows_loaded"] == 1
    assert result["rows_skipped"] == 0
    assert result["coverage_recorded"] is True
    delete_call = next(call for call in cur.execute.call_args_list if "DELETE FROM transactions" in call.args[0])
    assert delete_call.args[0] == "DELETE FROM transactions WHERE user_id = %s"
    assert delete_call.args[1] == (17,)
    assert any("DELETE FROM user_statement_coverage WHERE user_id = %s" in call.args[0] and call.args[1] == (17,) for call in cur.execute.call_args_list)
    assert any("INSERT INTO user_statement_coverage" in call.args[0] for call in cur.execute.call_args_list)
    assert len(bulk_calls) == 1
    assert bulk_calls[0][0] is cur
    assert "INSERT INTO transactions" in bulk_calls[0][1]
    assert bulk_calls[0][2] == [
        (17, date(2026, 1, 1), "Cafe Latte", -5.0, "Food", None, "cafe latte", False, "keyword_rule")
    ]
    assert bulk_calls[0][3] == 1000
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_pdf_without_valid_transactions_does_not_delete_existing_transactions(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    monkeypatch.setattr(main, "extract_pdf_transactions", lambda _content: ("", []))

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.upload_file(17, _upload("empty.pdf", b"pdf bytes"), (conn, cur)))

    assert error.value.status_code == 422
    cur.execute.assert_not_called()
    conn.commit.assert_not_called()


def test_bulk_upload_failure_after_delete_rolls_back_without_commit(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    bulk_calls = []

    def fail_bulk_insert(cursor, sql, records, page_size):
        bulk_calls.append((cursor, sql, list(records), page_size))
        raise RuntimeError("simulated database insert failure")

    monkeypatch.setattr(main, "execute_values", fail_bulk_insert)
    csv_content = (
        b"date,description,amount\n"
        b"2026-01-01,Coffee,-5.00\n"
        b"2026-01-02,Groceries,-20.00\n"
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(
                23,
                _upload("replacement.csv", csv_content),
                (conn, cur),
                mode="replace",
                confirm_replace=True,
                confirm_inr=True,
                coverage_start="2026-01-01",
                coverage_end="2026-01-31",
            )
        )

    assert error.value.status_code == 500
    executed_sql = [" ".join(call.args[0].split()).upper() for call in cur.execute.call_args_list]
    delete_index = next(index for index, sql in enumerate(executed_sql) if sql.startswith("DELETE FROM TRANSACTIONS"))
    assert executed_sql[delete_index] == "DELETE FROM TRANSACTIONS WHERE USER_ID = %S"
    assert cur.execute.call_args_list[delete_index].args[1] == (23,)
    assert len(bulk_calls) == 1
    assert len(bulk_calls[0][2]) == 2
    assert all(record[0] == 23 for record in bulk_calls[0][2])
    assert bulk_calls[0][3] == 1000
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_valid_pdf_upload_uses_one_bulk_insert(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    transactions = [
        {"date": "01-01-2026", "description": "Coffee Shop", "amount": -5.0},
        {"date": "02-01-2026", "description": "Grocery Store", "amount": -12.0},
    ]
    monkeypatch.setattr(main, "extract_pdf_transactions", lambda _content: ("synthetic", transactions))
    bulk_calls = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda cursor, sql, records, page_size: bulk_calls.append((cursor, sql, list(records), page_size)),
    )

    result = asyncio.run(
        main.upload_file(
            28,
            _upload("synthetic.pdf", b"pdf"),
            (conn, cur),
            mode="replace",
            confirm_replace=True,
            confirm_inr=True,
            coverage_start="2026-01-01",
            coverage_end="2026-01-31",
        )
    )

    assert result["rows_loaded"] == 2
    assert any("DELETE FROM transactions WHERE user_id = %s" in call.args[0] and call.args[1] == (28,) for call in cur.execute.call_args_list)
    assert len(bulk_calls) == 1
    assert [record[0] for record in bulk_calls[0][2]] == [28, 28]
    assert bulk_calls[0][3] == 1000
    conn.commit.assert_called_once()


def test_mixed_valid_and_invalid_pdf_rejects_without_replacement(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    transactions = [
        {"date": "01/01/2026", "description": "Valid coffee", "amount": -5.0},
        {"date": "31/02/2026", "description": "Invalid date", "amount": -7.0},
    ]
    bulk_calls = []
    monkeypatch.setattr(main, "extract_pdf_transactions", lambda _content: ("synthetic", transactions))
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda cursor, sql, records, page_size: bulk_calls.append(list(records)),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.upload_file(28, _upload("mixed.pdf", b"pdf bytes"), (conn, cur)))

    assert error.value.status_code == 422
    assert "1 transaction row(s) remain invalid" in error.value.detail
    assert not any("DELETE FROM TRANSACTIONS" in str(call.args[0]).upper() for call in cur.execute.call_args_list)
    assert bulk_calls == []
    conn.commit.assert_not_called()


def test_transaction_read_binds_the_supplied_authenticated_user_id():
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchall.return_value = [(10, date(2026, 1, 1), "Coffee", -5, "Food", False, "keyword_rule", "coffee")]

    result = main.get_transactions(response=main.Response(), user_id=31, db=(conn, cur))

    sql, params = cur.execute.call_args.args
    assert "WHERE user_id = %s" in sql
    assert params == (31,)
    assert {key: result[0][key] for key in ("id", "date", "description", "amount", "category", "needs_categorization")} == {
        "id": 10,
        "date": "2026-01-01",
        "description": "Coffee",
        "amount": -5,
        "category": "Food",
        "needs_categorization": False,
    }
    assert result[0]["categorization_explanation"]["explanation_method"] == "unavailable"


def test_transaction_search_date_filters_and_pagination_remain_user_scoped():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchall.return_value = [
        (1, date(2026, 1, 3), "market one", -5, "Food", False, "keyword_rule", "market one"),
        (2, date(2026, 1, 2), "market two", -7, "Food", False, "keyword_rule", "market two"),
        (3, date(2026, 1, 1), "market three", -8, "Food", False, "keyword_rule", "market three"),
    ]
    response = main.Response()

    result = main.get_transactions(
        response=response,
        user_id=31,
        db=(conn, cur),
        search="market",
        category="Food",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 1, 3),
        limit=2,
        offset=4,
    )

    sql, params = cur.execute.call_args.args
    assert "WHERE user_id = %s" in sql
    assert "description ILIKE %s" in sql
    assert "category = %s" in sql
    assert "date >= %s" in sql and "date <= %s" in sql
    assert params == (31, "%market%", "Food", date(2026, 1, 1), date(2026, 1, 3), 3, 4)
    assert len(result) == 2
    assert response.headers["X-Has-More"] == "true"


def test_transaction_delete_is_scoped_to_the_supplied_authenticated_user_id():
    conn = MagicMock()
    cur = MagicMock()

    result = main.delete_transactions(user_id=31, db=(conn, cur))

    assert cur.execute.call_count == 2
    assert "DELETE FROM transactions WHERE user_id = %s" in cur.execute.call_args_list[0].args[0]
    assert cur.execute.call_args_list[0].args[1] == (31,)
    assert "DELETE FROM user_statement_coverage WHERE user_id = %s" in cur.execute.call_args_list[1].args[0]
    assert cur.execute.call_args_list[1].args[1] == (31,)
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    assert result == {"message": "Transactions deleted successfully"}


def test_account_deletion_rolls_back_if_user_delete_fails(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.return_value = ("stored-bcrypt-hash",)
    cur.execute.side_effect = [None, None, None, None, RuntimeError("simulated user delete failure")]
    monkeypatch.setattr(main, "verify_password", lambda _plain, _stored: True)
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)

    with pytest.raises(HTTPException) as error:
        main.delete_account(
            confirmation=main.DeleteAccountRequest(password="current-password"),
            user_id=41,
            db=(conn, cur),
        )

    assert error.value.status_code == 500
    assert cur.execute.call_count == 5
    assert "FOR UPDATE" in cur.execute.call_args_list[0].args[0]
    assert cur.execute.call_args_list[0].args[1] == (41,)
    assert "DELETE FROM user_statement_coverage WHERE user_id = %s" in cur.execute.call_args_list[1].args[0]
    assert cur.execute.call_args_list[1].args[1] == (41,)
    assert "DELETE FROM transactions WHERE user_id = %s" in cur.execute.call_args_list[2].args[0]
    assert cur.execute.call_args_list[2].args[1] == (41,)
    assert "DELETE FROM login_rate_limits WHERE bucket_key = %s" in cur.execute.call_args_list[3].args[0]
    assert "DELETE FROM users WHERE id = %s" in cur.execute.call_args_list[4].args[0]
    assert cur.execute.call_args_list[4].args[1] == (41,)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_account_deletion_rejects_blank_and_wrong_password_without_deleting(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    with pytest.raises(HTTPException) as blank_error:
        main.delete_account(
            confirmation=main.DeleteAccountRequest(password="   "),
            user_id=41,
            db=(conn, cur),
        )
    assert blank_error.value.status_code == 422
    cur.execute.assert_not_called()
    conn.commit.assert_not_called()

    recorded = []
    cur.fetchone.return_value = ("stored-hash",)
    monkeypatch.setattr(main, "verify_password", lambda _pw, _h: False)
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        main,
        "_record_rate_limit_failure",
        lambda _conn, buckets, *_args, **_kwargs: recorded.extend(buckets),
    )

    with pytest.raises(HTTPException) as wrong_error:
        main.delete_account(
            confirmation=main.DeleteAccountRequest(password="wrong-password"),
            user_id=41,
            db=(conn, cur),
        )
    assert wrong_error.value.status_code == 403
    assert wrong_error.value.detail == "Password confirmation failed"
    assert cur.execute.call_count == 1
    assert "FOR UPDATE" in cur.execute.call_args_list[0].args[0]
    assert not any("DELETE" in str(c.args[0]) for c in cur.execute.call_args_list)
    assert len(recorded) == 1
    assert recorded[0][1] == "delete_account_user"
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_account_deletion_succeeds_with_correct_password(monkeypatch):
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.return_value = ("stored-hash",)
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: pw == "correct-password")
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)

    result = main.delete_account(
        confirmation=main.DeleteAccountRequest(password="correct-password"),
        user_id=55,
        db=(conn, cur),
    )
    assert result == {"message": "Account deleted successfully"}
    assert cur.execute.call_count == 5
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_account_deletion_http_requires_auth_and_password(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main.app.router, "on_startup", [])
    unauth = TestClient(main.app).request(
        "DELETE", "/delete-account", json={"password": "any-password"}
    )
    assert unauth.status_code == 401

    main.app.dependency_overrides[main.get_current_user_id] = lambda: 41
    main.app.dependency_overrides[main.get_db] = lambda: (MagicMock(), MagicMock())
    try:
        missing = TestClient(main.app).delete("/delete-account")
        assert missing.status_code == 422
    finally:
        main.app.dependency_overrides.clear()


def test_account_deletion_fails_closed_when_rate_limit_storage_unavailable():
    conn = MagicMock()
    rl_cursor = MagicMock()
    rl_cursor.execute.side_effect = RuntimeError("db down")
    conn.cursor.return_value.__enter__.return_value = rl_cursor
    cur = MagicMock()

    with pytest.raises(HTTPException) as error:
        main.delete_account(
            confirmation=main.DeleteAccountRequest(password="correct-password"),
            user_id=41,
            db=(conn, cur),
        )
    assert error.value.status_code == 503
    cur.execute.assert_not_called()
    conn.commit.assert_not_called()


def test_request_database_dependency_rolls_back_and_closes_on_error(monkeypatch):
    conn, cursor = MagicMock(), MagicMock()
    conn.cursor.return_value = cursor
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    request = Request({"type": "http", "headers": [], "method": "GET", "path": "/", "query_string": b""})
    dependency = main.get_db(request)

    provided_db = next(dependency)
    assert provided_db == (conn, cursor)
    with pytest.raises(RuntimeError, match="simulated endpoint failure"):
        dependency.throw(RuntimeError("simulated endpoint failure"))

    conn.rollback.assert_called_once()
    cursor.close.assert_called_once()
    conn.close.assert_called_once()
    assert request.state.db_connection is None


def test_manual_category_and_merchant_rules_require_authentication(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main.app.router, "on_startup", [])
    factory = MagicMock(side_effect=AssertionError("DB must not be accessed"))
    monkeypatch.setattr(main, "get_db_connection", factory)
    client = TestClient(main.app)

    assert client.put("/transactions/1/category", json={"category": "Food"}).status_code == 401
    assert client.get("/merchant-rules").status_code == 401
    assert client.put("/merchant-rules/1", json={"category": "Food"}).status_code == 401
    assert client.delete("/merchant-rules/1").status_code == 401
    factory.assert_not_called()


def test_manual_category_update_locks_row_remembers_rule_and_respects_defaults():
    assert main.CategoryUpdateRequest(category="Food").apply_to_matching is False
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("UPI/SWIGGY/123456789012/alice@okaxis", "Others", True), (12,)]

    result = main.update_transaction_category(
        12,
        main.CategoryUpdateRequest(category="  Groceries  ", remember_merchant=True),
        user_id=7,
        db=(conn, cur),
    )

    assert result == {
        "status": "success",
        "transaction_id": 12,
        "category": "Groceries",
        "needs_categorization": False,
        "categorization_source": "manual",
        "merchant_rule_saved": True,
        "transactions_updated": 1,
    }
    lock_sql, lock_params = cur.execute.call_args_list[0].args
    assert "FOR UPDATE" in lock_sql
    assert "id = %s AND user_id = %s" in lock_sql
    assert lock_params == (12, 7)
    update_sql, update_params = cur.execute.call_args_list[1].args
    assert "categorization_source = 'manual'" in update_sql
    assert "needs_categorization = FALSE" in update_sql
    assert update_params == ("Groceries", "swiggy", 12, 7)
    rule_sql, rule_params = cur.execute.call_args_list[2].args
    assert "user_merchant_rules" in rule_sql
    assert rule_params == (7, "swiggy", "Swiggy", "Groceries")
    conn.commit.assert_called_once()


def test_manual_category_update_rejects_cross_user_invalid_and_generic_remember():
    conn, cur = MagicMock(), MagicMock()
    with pytest.raises(HTTPException) as bad_cat:
        main.update_transaction_category(
            12, main.CategoryUpdateRequest(category="NotACategory"), user_id=7, db=(conn, cur)
        )
    assert bad_cat.value.status_code == 422
    cur.execute.assert_not_called()

    cur.fetchone.return_value = None
    with pytest.raises(HTTPException) as missing:
        main.update_transaction_category(
            44, main.CategoryUpdateRequest(category="Food"), user_id=7, db=(conn, cur)
        )
    assert missing.value.status_code == 404
    assert cur.execute.call_args.args[1] == (44, 7)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()

    conn2, cur2 = MagicMock(), MagicMock()
    cur2.fetchone.return_value = ("STORE-123456", "Others", True)
    with pytest.raises(HTTPException) as generic:
        main.update_transaction_category(
            15,
            main.CategoryUpdateRequest(category="Shopping", remember_merchant=True),
            user_id=7,
            db=(conn2, cur2),
        )
    assert generic.value.status_code == 422
    conn2.rollback.assert_called_once()
    conn2.commit.assert_not_called()


def test_manual_category_apply_to_matching_only_updates_eligible_same_merchant_rows():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = ("XYZ Bistro", "Others", True)
    cur.fetchall.side_effect = [
        [
            (10, "XYZ Bistro", None),
            (11, "UPI/XYZ BISTRO/1234567890", "xyz bistro"),
            (12, "Unrelated Vendor", "unrelated vendor"),
        ],
        [(10,), (11,)],
    ]

    result = main.update_transaction_category(
        10,
        main.CategoryUpdateRequest(category="Food", apply_to_matching=True),
        user_id=7,
        db=(conn, cur),
    )

    assert result["transactions_updated"] == 2
    lock_target_sql = cur.execute.call_args_list[0].args[0]
    assert "FOR UPDATE" in lock_target_sql
    lock_candidates_sql = cur.execute.call_args_list[1].args[0]
    assert "FOR UPDATE" in lock_candidates_sql
    assert "lower(btrim(category)) = 'others'" in lock_candidates_sql
    update_params = cur.execute.call_args_list[2].args[1]
    assert update_params == ("Food", "xyz bistro", 7, [10, 11])
    conn.commit.assert_called_once()


def test_manual_category_apply_to_matching_refuses_already_categorized_target():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = ("XYZ Bistro", "Food", False)

    with pytest.raises(HTTPException) as conflict:
        main.update_transaction_category(
            10,
            main.CategoryUpdateRequest(category="Shopping", apply_to_matching=True),
            user_id=7,
            db=(conn, cur),
        )

    assert conflict.value.status_code == 409
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_manual_category_update_rolls_back_when_rule_upsert_fails():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("Freshmart Grocery", "Others", True), (12,)]
    cur.execute.side_effect = [None, None, RuntimeError("simulated rule upsert failure")]

    with pytest.raises(HTTPException) as error:
        main.update_transaction_category(
            12,
            main.CategoryUpdateRequest(category="Groceries", remember_merchant=True),
            user_id=7,
            db=(conn, cur),
        )

    assert error.value.status_code == 500
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_merchant_rule_crud_is_user_scoped_strips_input_and_forward_only():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchall.return_value = [(1, "Netflix", "netflix", "Food")]
    listed = main.list_merchant_rules(user_id=7, db=(conn, cur))
    assert listed == [{"id": 1, "merchant": "Netflix", "normalized_merchant": "netflix", "category": "Food"}]
    assert cur.execute.call_args.args[1] == (7,)

    # Separate request model carries only category.
    assert set(main.MerchantRuleUpdateRequest.model_fields) == {"category"}

    with pytest.raises(HTTPException) as bad:
        main.update_merchant_rule(1, main.MerchantRuleUpdateRequest(category="Invalid"), user_id=7, db=(conn, cur))
    assert bad.value.status_code == 422

    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = (1,)
    updated = main.update_merchant_rule(1, main.MerchantRuleUpdateRequest(category="  Subscriptions  "), user_id=7, db=(conn, cur))
    assert updated == {"status": "success", "rule_id": 1, "category": "Subscriptions"}
    assert cur.execute.call_count == 1
    assert "UPDATE user_merchant_rules" in cur.execute.call_args.args[0]
    assert cur.execute.call_args.args[1] == ("Subscriptions", 1, 7)
    assert not any("UPDATE transactions" in str(c.args[0]) for c in cur.execute.call_args_list)
    conn.commit.assert_called_once()

    # Cross-user update and delete return 404 and roll back.
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = None
    with pytest.raises(HTTPException) as not_found_put:
        main.update_merchant_rule(99, main.MerchantRuleUpdateRequest(category="Food"), user_id=7, db=(conn, cur))
    assert not_found_put.value.status_code == 404
    conn.rollback.assert_called_once()

    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = None
    with pytest.raises(HTTPException) as not_found_del:
        main.delete_merchant_rule(99, user_id=7, db=(conn, cur))
    assert not_found_del.value.status_code == 404
    conn.rollback.assert_called_once()

    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = (1,)
    deleted = main.delete_merchant_rule(1, user_id=7, db=(conn, cur))
    assert deleted == {"message": "Merchant rule deleted"}
    assert cur.execute.call_count == 1
    assert "DELETE FROM user_merchant_rules" in cur.execute.call_args.args[0]
    assert not any("transactions" in str(c.args[0]) for c in cur.execute.call_args_list)
    conn.commit.assert_called_once()

    conn, cur = MagicMock(), MagicMock()
    cur.execute.side_effect = RuntimeError("db error")
    with pytest.raises(HTTPException) as err_list:
        main.list_merchant_rules(user_id=7, db=(conn, cur))
    assert err_list.value.status_code == 500
    conn.rollback.assert_called_once()
