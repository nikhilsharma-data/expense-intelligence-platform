"""Mocked API checks for the statement preview and import workflow."""

import asyncio
import json
from datetime import date
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

import main


def _upload(filename, content):
    return UploadFile(filename=filename, file=BytesIO(content))


def _db(existing_count=0, existing_rows=(), account_currency="INR", merchant_rules=()):
    connection, cursor = MagicMock(), MagicMock()
    cursor.fetchone.side_effect = [(account_currency,), (existing_count,)]
    cursor.fetchall.side_effect = [list(existing_rows), list(merchant_rules)]
    return connection, cursor


def _call_upload(user_id, filename, content, db, **kwargs):
    defaults = {
        "mode": "append",
        "preview_only": False,
        "confirm_replace": False,
        "confirm_inr": True,
        "confirm_exclusions": False,
        "corrections_json": "{}",
        "exclude_invalid_rows_json": "[]",
        "exclude_duplicate_rows_json": "[]",
        "coverage_start": "2026-01-01",
        "coverage_end": "2026-12-31",
    }
    defaults.update(kwargs)
    return asyncio.run(main.upload_file(user_id, _upload(filename, content), db, **defaults))


def _has_sql(cursor, fragment):
    return any(fragment.lower() in str(call.args[0]).lower() for call in cursor.execute.call_args_list)


def test_preview_reports_rows_totals_and_duplicate_candidates_without_mutation(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-5.00\n"
    connection, cursor = _db(
        existing_count=1,
        existing_rows=[(date(2026, 5, 1), "Café", -5.0)],
    )
    monkeypatch.setattr(main, "execute_values", MagicMock())

    result = _call_upload(51, "statement.csv", content, (connection, cursor), preview_only=True)

    assert result["status"] == "preview"
    assert result["rows_detected"] == 1
    assert result["rows_valid"] == 1
    assert result["rows_invalid"] == 0
    assert result["total_expenses"] == 5.0
    assert result["rows_accepted"] == 1
    assert result["duplicate_candidates"][0]["row_number"] == 2
    assert all(str(call.args[0]).lstrip().upper().startswith("SELECT") for call in cursor.execute.call_args_list)
    main.execute_values.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_called_once()


def test_invalid_row_can_be_corrected_and_backend_revalidates_before_append(monkeypatch):
    connection, cursor = _db()
    inserted = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda _cursor, _sql, records, page_size: inserted.extend(records),
    )
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Cafe,-5.00\n"
        b"not-a-date,Repair,-8.00\n"
    )

    result = _call_upload(
        52,
        "statement.csv",
        content,
        (connection, cursor),
        corrections_json=json.dumps({"3": {"date": "2026-05-02"}}),
    )

    assert result["rows_corrected"] == 1
    assert result["rows_invalid"] == 0
    assert result["rows_loaded"] == 2
    assert inserted == [
        (52, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule"),
        (52, date(2026, 5, 2), "Repair", -8.0, "Others", None, "repair", True, "fallback"),
    ]
    assert not _has_sql(cursor, "DELETE FROM transactions")
    connection.commit.assert_called_once()


def test_invalid_row_exclusion_requires_explicit_acknowledgement(monkeypatch):
    connection, cursor = _db()
    inserted = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda _cursor, _sql, records, page_size: inserted.extend(records),
    )
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Cafe,-5.00\n"
        b"not-a-date,Repair,-8.00\n"
    )

    with pytest.raises(HTTPException) as error:
        _call_upload(
            53,
            "statement.csv",
            content,
            (connection, cursor),
            exclude_invalid_rows_json="[3]",
        )

    assert error.value.status_code == 400
    assert "confirm the rows" in error.value.detail.lower()
    assert inserted == []
    assert not _has_sql(cursor, "DELETE FROM transactions")
    connection.commit.assert_not_called()

    connection, cursor = _db()
    inserted = []
    result = _call_upload(
        53,
        "statement.csv",
        content,
        (connection, cursor),
        exclude_invalid_rows_json="[3]",
        confirm_exclusions=True,
    )
    assert result["rows_excluded"] == 1
    assert result["rows_loaded"] == 1
    assert inserted == [(53, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule")]


def test_replace_requires_confirmation_before_delete_or_insert(monkeypatch):
    connection, cursor = _db()
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-5.00\n"

    with pytest.raises(HTTPException) as error:
        _call_upload(54, "statement.csv", content, (connection, cursor), mode="replace")

    assert error.value.status_code == 400
    assert "confirm replace" in error.value.detail.lower()
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert inserted == []
    connection.commit.assert_not_called()


def test_append_keeps_identical_repeated_purchases_by_default_and_scopes_duplicates(monkeypatch):
    existing = [(date(2026, 5, 1), "Cafe", -5.0)]
    connection, cursor = _db(existing_count=1, existing_rows=existing)
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Cafe,-5.00\n"
        b"2026-05-01,Cafe,-5.00\n"
    )

    result = _call_upload(55, "repeat.csv", content, (connection, cursor))

    assert len(result["duplicate_candidates"]) == 2
    assert result["rows_loaded"] == 2
    assert inserted == [
        (55, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule"),
        (55, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule"),
    ]
    assert not _has_sql(cursor, "DELETE FROM transactions")
    sql_calls = [call for call in cursor.execute.call_args_list if "SELECT date, description, amount" in call.args[0]]
    assert sql_calls and "WHERE user_id = %s" in sql_calls[0].args[0]
    assert sql_calls[0].args[1][0] == 55


def test_user_can_explicitly_exclude_one_duplicate_candidate(monkeypatch):
    connection, cursor = _db(
        existing_count=1,
        existing_rows=[(date(2026, 5, 1), "Cafe", -5.0)],
    )
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Cafe,-5.00\n"
        b"2026-05-01,Cafe,-5.00\n"
    )

    result = _call_upload(
        56,
        "repeat.csv",
        content,
        (connection, cursor),
        exclude_duplicate_rows_json="[3]",
        confirm_exclusions=True,
    )

    assert result["rows_excluded"] == 1
    assert result["rows_loaded"] == 1
    assert inserted == [(56, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule")]
    assert not _has_sql(cursor, "DELETE FROM transactions")


def test_replace_bulk_insert_failure_rolls_back_after_scoped_delete(monkeypatch):
    connection, cursor = _db()

    def fail_insert(*_args, **_kwargs):
        raise RuntimeError("synthetic insert failure")

    monkeypatch.setattr(main, "execute_values", fail_insert)
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-5.00\n"

    with pytest.raises(HTTPException) as error:
        _call_upload(
            57,
            "statement.csv",
            content,
            (connection, cursor),
            mode="replace",
            confirm_replace=True,
        )

    assert error.value.status_code == 500
    delete_call = next(call for call in cursor.execute.call_args_list if "DELETE FROM transactions" in call.args[0])
    assert delete_call.args[1] == (57,)
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_upload_api_accepts_multipart_form_contract_with_authenticated_user(monkeypatch):
    connection, cursor = _db()
    inserted = []
    monkeypatch.setattr(main.app.router, "on_startup", [])
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda _cursor, _sql, rows, page_size: inserted.extend(rows),
    )
    previous_overrides = dict(main.app.dependency_overrides)
    main.app.dependency_overrides[main.get_current_user_id] = lambda: 58
    main.app.dependency_overrides[main.get_db] = lambda: (connection, cursor)
    try:
        response = TestClient(main.app).post(
            "/upload",
            files={"file": ("api.csv", b"Date,Description,Amount\n2026-05-01,Cafe,-5.00\n", "text/csv")},
            data={
                "mode": "append",
                "preview_only": "false",
                "confirm_inr": "true",
                "corrections_json": "{}",
                "exclude_invalid_rows_json": "[]",
                "exclude_duplicate_rows_json": "[]",
                "coverage_start": "2026-05-01",
                "coverage_end": "2026-05-31",
            },
        )
    finally:
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(previous_overrides)

    assert response.status_code == 200
    assert response.json()["rows_loaded"] == 1
    assert inserted == [(58, date(2026, 5, 1), "Cafe", -5.0, "Food", None, "cafe", False, "keyword_rule")]
    assert cursor.execute.call_args_list[0].args[1] == (58,)
    assert cursor.execute.call_args_list[1].args[1] == (58,)


def test_preview_totals_exclude_invalid_and_excluded_duplicate_rows():
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Salary,100.00\n"
        b"2026-05-01,Cafe,-25.00\n"
        b"2026-05-01,Cafe,-25.00\n"
        b"bad-date,Broken,-500.00\n"
    )
    connection, cursor = _db(
        existing_count=1,
        existing_rows=[(date(2026, 5, 1), "Cafe", -25.0)],
    )

    result = _call_upload(
        59,
        "totals.csv",
        content,
        (connection, cursor),
        preview_only=True,
        exclude_invalid_rows_json="[5]",
        exclude_duplicate_rows_json="[4]",
    )

    assert result["rows_detected"] == 4
    assert result["rows_valid"] == 3
    assert result["rows_invalid"] == 0
    assert result["rows_excluded"] == 2
    assert result["rows_accepted"] == 2
    assert result["total_income"] == 100.0
    assert result["total_expenses"] == 25.0
    assert len(result["transactions"]) == 2
    assert result["rows_accepted"] + result["rows_skipped"] == result["rows_detected"]


def test_invalid_row_correction_preserves_original_baseline_across_revalidation():
    content = (
        b"Date,Description,Amount\n"
        b"bad-date,Repair,bad-amount\n"
    )
    connection, cursor = _db()

    result = _call_upload(
        60,
        "partial_fix.csv",
        content,
        (connection, cursor),
        preview_only=True,
        corrections_json=json.dumps({"2": {"date": "2026-05-02"}}),
    )

    assert result["rows_invalid"] == 1
    row = result["invalid_rows"][0]
    assert row["date"] == "2026-05-02"
    assert row["amount"] == "bad-amount"
    assert row["original"] == {"date": "bad-date", "description": "Repair", "amount": "bad-amount"}


@pytest.mark.parametrize(
    "bad_corrections",
    [
        {"2": {"date": ["2026-05-02"]}},
        {"2": {"description": {"nested": "bad"}}},
        {"2": {"amount": True}},
        {"2": {"amount": None}},
        {"2": {"amount": ["10.00"]}},
        {"02": {"date": "2026-05-02"}},
        {"+2": {"date": "2026-05-02"}},
    ],
)
def test_decode_corrections_rejects_non_string_and_non_canonical_row_keys(bad_corrections):
    content = b"Date,Description,Amount\nbad-date,Repair,-10.00\n"
    connection, cursor = _db()

    with pytest.raises(HTTPException) as error:
        _call_upload(
            61,
            "bad_corrections.csv",
            content,
            (connection, cursor),
            preview_only=True,
            corrections_json=json.dumps(bad_corrections),
        )

    assert error.value.status_code == 400
    connection.commit.assert_not_called()


def test_decode_corrections_rejects_nonfinite_json_number():
    content = b"Date,Description,Amount\n2026-05-01,Repair,bad\n"
    connection, cursor = _db()

    with pytest.raises(HTTPException) as error:
        _call_upload(
            62,
            "nan_correction.csv",
            content,
            (connection, cursor),
            preview_only=True,
            corrections_json='{"2": {"amount": NaN}}',
        )

    assert error.value.status_code == 400


def test_append_to_existing_null_currency_rejects_unconfirmed_even_with_inr_header():
    content = b"Date,Description,Amount (INR)\n2026-05-01,Cafe,-10.00\n"
    connection, cursor = _db(existing_count=3, account_currency=None)

    with pytest.raises(HTTPException) as error:
        _call_upload(
            63,
            "inr_append.csv",
            content,
            (connection, cursor),
            mode="append",
            confirm_inr=False,
        )

    assert error.value.status_code == 422
    assert "confirm" in error.value.detail.lower()
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_unknown_currency_statement_on_null_account_requires_confirmation_then_persists(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-01,RS Enterprises,-10.00\n"
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))

    # Preview on NULL account never writes or persists currency.
    connection, cursor = _db(existing_count=0, account_currency=None)
    preview = _call_upload(
        64,
        "unknown_currency.csv",
        content,
        (connection, cursor),
        preview_only=True,
    )
    assert preview["source_currency_hint"] == "unknown"
    assert preview["account_currency"] is None
    assert preview["currency_confirmation_required"] is True
    assert not _has_sql(cursor, "UPDATE users")
    connection.rollback.assert_called_once()

    # Unconfirmed commit on NULL account rejects without updating users.account_currency.
    connection, cursor = _db(existing_count=0, account_currency=None)
    with pytest.raises(HTTPException) as error:
        _call_upload(
            64,
            "unknown_currency.csv",
            content,
            (connection, cursor),
            confirm_inr=False,
        )
    assert error.value.status_code == 422
    assert not _has_sql(cursor, "UPDATE users")
    connection.commit.assert_not_called()
    connection.rollback.assert_called_once()

    # Confirmed commit persists INR in the same transaction as the inserted rows.
    connection, cursor = _db(existing_count=0, account_currency=None)
    result = _call_upload(
        64,
        "unknown_currency.csv",
        content,
        (connection, cursor),
        confirm_inr=True,
    )
    assert result["status"] == "success"
    assert result["account_currency"] == "INR"
    assert result["currency_persisted"] is True
    update_call = next(call for call in cursor.execute.call_args_list if "UPDATE users" in str(call.args[0]))
    assert "account_currency = 'INR'" in update_call.args[0]
    assert "account_currency IS NULL" in update_call.args[0]
    assert update_call.args[1] == (64,)
    assert inserted == [(64, date(2026, 5, 1), "RS Enterprises", -10.0, "Others", None, "rs enterprises", True, "fallback")]
    connection.commit.assert_called_once()


def test_persisted_inr_account_is_reused_on_subsequent_imports_without_update(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-02,Cafe,-15.00\n"
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))
    connection, cursor = _db(existing_count=2, account_currency="INR")

    preview = _call_upload(
        65,
        "followup.csv",
        content,
        (connection, cursor),
        preview_only=True,
        confirm_inr=False,
    )
    assert preview["account_currency"] == "INR"
    assert preview["currency_confirmation_required"] is False

    connection, cursor = _db(existing_count=2, account_currency="INR")
    result = _call_upload(
        65,
        "followup.csv",
        content,
        (connection, cursor),
        mode="append",
        confirm_inr=False,
    )
    assert result["status"] == "success"
    assert result["account_currency"] == "INR"
    assert result["currency_persisted"] is False
    assert not _has_sql(cursor, "UPDATE users")
    assert inserted == [(65, date(2026, 5, 2), "Cafe", -15.0, "Food", None, "cafe", False, "keyword_rule")]
    connection.commit.assert_called_once()


def test_append_rejects_incompatible_stored_and_foreign_statement_currencies(monkeypatch):
    monkeypatch.setattr(main, "execute_values", MagicMock())
    usd_csv = b"Date,Description,Amount,Currency\n2026-05-01,Cafe,-10.00,USD\n"
    connection, cursor = _db(existing_count=1, account_currency="INR")
    with pytest.raises(HTTPException) as foreign_error:
        _call_upload(66, "usd.csv", usd_csv, (connection, cursor), mode="append", confirm_inr=True)
    assert foreign_error.value.status_code == 422
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    main.execute_values.assert_not_called()
    connection.commit.assert_not_called()

    inr_csv = b"Date,Description,Amount (INR)\n2026-05-01,Cafe,-10.00\n"
    connection, cursor = _db(existing_count=1, account_currency="USD")
    with pytest.raises(HTTPException) as mismatch_error:
        _call_upload(66, "inr.csv", inr_csv, (connection, cursor), mode="append", confirm_inr=True)
    assert mismatch_error.value.status_code == 409
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    main.execute_values.assert_not_called()
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_failed_replace_rolls_back_currency_persistence_and_delete(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-10.00\n"
    connection, cursor = _db(existing_count=2, account_currency=None)

    def fail_insert(*_args, **_kwargs):
        raise RuntimeError("simulated bulk insert failure")

    monkeypatch.setattr(main, "execute_values", fail_insert)

    with pytest.raises(HTTPException) as error:
        _call_upload(
            67,
            "replace.csv",
            content,
            (connection, cursor),
            mode="replace",
            confirm_replace=True,
            confirm_inr=True,
        )

    assert error.value.status_code == 500
    assert _has_sql(cursor, "DELETE FROM transactions")
    assert _has_sql(cursor, "UPDATE users")
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_upload_currency_lookup_rejects_deleted_authenticated_user():
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-10.00\n"
    connection, cursor = MagicMock(), MagicMock()
    cursor.fetchone.return_value = None

    with pytest.raises(HTTPException) as error:
        _call_upload(68, "statement.csv", content, (connection, cursor))

    assert error.value.status_code == 401
    assert cursor.execute.call_args_list[0].args[1] == (68,)
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_upload_applies_user_merchant_rules_on_commit_and_keeps_preview_read_only(monkeypatch):
    content = (
        b"Date,Description,Amount,UTR\n"
        b"2026-05-01,UPI NETFLIX REF 123456,-199.00,UTR-1\n"
        b"2026-05-02,XYZ UNKNOWN MERCH,-50.00,UTR-2\n"
        b"2026-05-03,SWIGGY ORDER 9981,-300.00,UTR-3\n"
    )
    preview_conn, preview_cur = _db(merchant_rules=[("netflix", "Food")])
    preview = _call_upload(71, "statement.csv", content, (preview_conn, preview_cur), preview_only=True)
    assert preview["status"] == "preview"
    assert not _has_sql(preview_cur, "user_merchant_rules")
    assert not _has_sql(preview_cur, "DELETE FROM transactions")
    preview_conn.rollback.assert_called_once()
    preview_conn.commit.assert_not_called()

    commit_conn, commit_cur = _db(merchant_rules=[("netflix", "Food")])
    inserted = []
    monkeypatch.setattr(main, "execute_values", lambda _cursor, _sql, rows, page_size: inserted.extend(rows))
    result = _call_upload(71, "statement.csv", content, (commit_conn, commit_cur))
    assert result["status"] == "success"
    assert result["rows_loaded"] == 3
    rule_call = next(call for call in commit_cur.execute.call_args_list if "user_merchant_rules" in str(call.args[0]))
    assert rule_call.args[1] == (71,)
    assert inserted == [
        (71, date(2026, 5, 1), "UPI NETFLIX REF 123456", -199.0, "Food", "UTR-1", "netflix", False, "merchant_rule"),
        (71, date(2026, 5, 2), "XYZ UNKNOWN MERCH", -50.0, "Others", "UTR-2", "xyz unknown merch", True, "fallback"),
        (71, date(2026, 5, 3), "SWIGGY ORDER 9981", -300.0, "Food", "UTR-3", "swiggy", False, "keyword_rule"),
    ]
    commit_conn.commit.assert_called_once()


def test_extract_statement_period_is_conservative_and_never_infers_from_rows():
    from statement_parser import extract_statement_period

    assert extract_statement_period("Statement Period: 01-01-2026 to 31-01-2026") == (
        date(2026, 1, 1),
        date(2026, 1, 31),
    )
    assert extract_statement_period("Billing Period: 01 Feb 2026 - 28 Feb 2026") == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )
    # Inverted, missing, or conflicting metadata returns (None, None).
    assert extract_statement_period("Statement Period: 2026-02-01 to 2026-01-01") == (None, None)
    assert extract_statement_period("01/01/2026 COFFEE SHOP 5.00\n31/03/2026 BUS 10.00") == (None, None)
    assert extract_statement_period(
        "Statement Period: 2026-01-01 to 2026-01-31\nStatement Period: 2026-02-01 to 2026-02-28"
    ) == (None, None)


def test_upload_requires_coverage_on_commit_and_rejects_out_of_period_rows(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-10,Cafe,-5.00\n"
    monkeypatch.setattr(main, "execute_values", MagicMock())

    # Preview succeeds without coverage dates.
    preview_conn, preview_cur = _db()
    preview = _call_upload(
        75, "statement.csv", content, (preview_conn, preview_cur),
        preview_only=True, coverage_start=None, coverage_end=None,
    )
    assert preview["status"] == "preview"
    assert preview["statement_period_start"] is None
    assert preview["coverage_recorded"] is False

    # Commit without coverage dates is rejected before any write.
    conn, cur = _db()
    with pytest.raises(HTTPException) as missing_err:
        _call_upload(
            75, "statement.csv", content, (conn, cur),
            coverage_start=None, coverage_end=None,
        )
    assert missing_err.value.status_code == 422
    assert "statement coverage" in missing_err.value.detail.lower()
    assert not _has_sql(cur, "INSERT INTO user_statement_coverage")
    main.execute_values.assert_not_called()
    conn.commit.assert_not_called()

    # Partial coverage date pair returns 400.
    conn, cur = _db()
    with pytest.raises(HTTPException) as partial_err:
        _call_upload(
            75, "statement.csv", content, (conn, cur),
            coverage_start="2026-05-01", coverage_end=None,
        )
    assert partial_err.value.status_code == 400

    # Out-of-period accepted transaction is rejected before any write.
    conn, cur = _db()
    with pytest.raises(HTTPException) as outside_err:
        _call_upload(
            75, "statement.csv", content, (conn, cur),
            coverage_start="2026-04-01", coverage_end="2026-04-30",
        )
    assert outside_err.value.status_code == 422
    assert "outside the confirmed statement coverage period" in outside_err.value.detail
    conn.commit.assert_not_called()


def test_upload_coverage_replace_append_and_rollback(monkeypatch):
    content = b"Date,Description,Amount\n2026-05-10,Cafe,-5.00\n"
    monkeypatch.setattr(main, "execute_values", MagicMock())

    # Append records coverage without deleting old coverage.
    conn, cur = _db()
    append_res = _call_upload(
        76, "may.csv", content, (conn, cur),
        mode="append", coverage_start="2026-05-01", coverage_end="2026-05-31",
    )
    assert append_res["coverage_recorded"] is True
    assert append_res["statement_period_source"] == "user_confirmed"
    assert not _has_sql(cur, "DELETE FROM user_statement_coverage")
    assert _has_sql(cur, "INSERT INTO user_statement_coverage")
    conn.commit.assert_called_once()

    # Replace deletes user's old coverage and records new coverage atomically.
    conn, cur = _db()
    replace_res = _call_upload(
        76, "may.csv", content, (conn, cur),
        mode="replace", confirm_replace=True,
        coverage_start="2026-05-01", coverage_end="2026-05-31",
    )
    assert replace_res["coverage_recorded"] is True
    assert _has_sql(cur, "DELETE FROM user_statement_coverage WHERE user_id = %s")
    assert _has_sql(cur, "INSERT INTO user_statement_coverage")

    # Failure during coverage insert rolls back transactions, coverage, and currency.
    conn, cur = _db(account_currency=None)

    def fail_on_coverage_insert(query, params=None):
        if "INSERT INTO user_statement_coverage" in str(query):
            raise RuntimeError("simulated coverage insert failure")

    cur.execute.side_effect = fail_on_coverage_insert
    with pytest.raises(HTTPException) as err:
        _call_upload(
            76, "may.csv", content, (conn, cur),
            mode="replace", confirm_replace=True, confirm_inr=True,
            coverage_start="2026-05-01", coverage_end="2026-05-31",
        )
    assert err.value.status_code == 500
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_zero_transaction_statement_coverage_endpoint_is_user_scoped_and_append_only():
    # Rejects missing explicit confirmation.
    conn, cur = MagicMock(), MagicMock()
    payload = main.StatementCoverageCreateRequest(
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
        confirm_zero_transactions=False,
    )
    with pytest.raises(HTTPException) as confirm_err:
        main.record_zero_transaction_coverage(payload, user_id=77, db=(conn, cur))
    assert confirm_err.value.status_code == 400
    cur.execute.assert_not_called()

    # Rejects inverted period.
    bad = main.StatementCoverageCreateRequest(
        period_start=date(2026, 3, 1),
        period_end=date(2026, 2, 1),
        confirm_zero_transactions=True,
    )
    with pytest.raises(HTTPException) as order_err:
        main.record_zero_transaction_coverage(bad, user_id=77, db=(conn, cur))
    assert order_err.value.status_code == 422

    # Valid zero-tx coverage records without touching transactions or account_currency.
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.return_value = (77,)
    ok = main.StatementCoverageCreateRequest(
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
        confirm_zero_transactions=True,
    )
    result = main.record_zero_transaction_coverage(ok, user_id=77, db=(conn, cur))
    assert result == {
        "status": "recorded",
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "source": "user_confirmed",
    }
    assert not _has_sql(cur, "DELETE FROM")
    assert not _has_sql(cur, "UPDATE users")
    assert not _has_sql(cur, "INSERT INTO transactions")
    conn.commit.assert_called_once()

    # GET /statement-coverage scopes both queries to authenticated user_id.
    conn, cur = MagicMock(), MagicMock()
    cur.fetchall.side_effect = [
        [(date(2026, 2, 1), date(2026, 2, 28))],
        [],
    ]
    cov = main.get_statement_coverage(user_id=77, db=(conn, cur))
    assert cov["complete_months"] == ["2026-02"]
    assert all(call.args[1] == (77,) for call in cur.execute.call_args_list)


def test_pdf_extracted_metadata_is_preserved_in_preview_and_commit(monkeypatch):
    monkeypatch.setattr(
        main,
        "extract_pdf_transactions",
        lambda _content: (
            "Statement Period: 01-01-2026 to 31-01-2026\n01/01/2026 CAFE 10.00(Dr)",
            [{"date": "01/01/2026", "description": "CAFE", "amount": -10.0}],
        ),
    )
    monkeypatch.setattr(main, "execute_values", MagicMock())
    conn, cur = _db()
    result = _call_upload(
        78, "bank.pdf", b"pdf", (conn, cur),
        coverage_start=None, coverage_end=None,
    )
    assert result["statement_period_start"] == "2026-01-01"
    assert result["statement_period_end"] == "2026-01-31"
    assert result["statement_period_source"] == "extracted_metadata"
    assert result["coverage_recorded"] is True
