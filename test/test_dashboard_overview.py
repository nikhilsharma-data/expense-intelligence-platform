from datetime import date, datetime, timedelta, timezone
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import jwt
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

import main

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard.py"


def _token(user_id=73, token_version=4):
    return jwt.encode(
        {
            "sub": str(user_id),
            "token_version": token_version,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        main.JWT_SECRET_KEY,
        algorithm=main.JWT_ALGORITHM,
    )


def test_dashboard_overview_builds_existing_sections_from_synthetic_rows():
    rows = [
        (date(2026, 1, 5), "Salary", 1000, "Income"),
        (date(2026, 1, 4), "Grocery Store", -30, "Groceries"),
        (date(2026, 1, 3), "Coffee", -10, "Food"),
        (date(2025, 12, 28), "Cafe", -20, "Food"),
    ]

    overview = main.build_dashboard_overview(rows, "all")

    assert overview["summary"] == {
        "total": 940.0,
        "total_expense": 60.0,
        "total_income": 1000.0,
        "savings_percent": 94.0,
    }
    assert overview["categories"] == [
        {"category": "Groceries", "total": 30.0},
        {"category": "Food", "total": 30.0},
    ]
    assert overview["trend"] == [
        {"month": "Dec-25", "total": -20.0, "income": 0.0, "expenses": 20.0, "coverage_status": "uncovered"},
        {"month": "Jan-26", "total": 960.0, "income": 1000.0, "expenses": 40.0, "coverage_status": "uncovered"},
    ]
    assert len(overview["transactions"]) == 4
    assert overview["transactions"][0]["description"] == "Salary"
    assert all(set(tx) == {"date", "description", "amount", "category"} for tx in overview["transactions"])
    assert overview["transactions_total"] == 4
    assert overview["available_categories"] == list(main.SUPPORTED_CATEGORIES)
    assert len(overview["available_categories"]) == 19
    assert overview["needs_categorization_count"] == 0
    assert overview["coverage"]["has_coverage"] is False
    assert overview["coverage"]["complete_months"] == []
    assert overview["forecast"]["available"] is False
    assert overview["forecast"]["history_months"] == 0
    assert "research_evaluation" not in overview


def test_dashboard_overview_filters_date_sensitive_sections_but_keeps_history():
    today = date.today()
    recent = today - timedelta(days=2)
    old = today - timedelta(days=60)
    overview = main.build_dashboard_overview(
        [
            (recent, "Recent", -20, "Food"),
            (old, "Older", -80, "Shopping"),
        ],
        "30d",
    )

    assert overview["summary"]["total_expense"] == 20
    assert overview["categories"] == [{"category": "Food", "total": 20.0}]
    assert len(overview["transactions"]) == 2
    assert overview["forecast"]["available"] is False
    assert overview["forecast"]["total_imported_expense_transactions"] == 2


def test_dashboard_overview_is_authenticated_scoped_and_uses_one_transaction_query(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    conn = MagicMock()
    auth_cursor = MagicMock()
    auth_cursor.fetchone.return_value = (4, "user", True, "Synthetic User", "synthetic@example.com")
    conn.cursor.return_value.__enter__.return_value = auth_cursor
    query_cursor = conn.cursor.return_value
    query_cursor.fetchall.side_effect = [
        [
            (date(2026, 1, 5), "Salary", 1000, "Income", 1, False),
            (date(2026, 1, 4), "Mystery", -20, "Others", 2, True),
        ],
        [(date(2026, 1, 1), date(2026, 1, 31))],
    ]
    query_cursor.fetchone.return_value = ("INR",)
    connection_factory = MagicMock(return_value=conn)
    monkeypatch.setattr(main, "get_db_connection", connection_factory)
    headers = {"Authorization": f"Bearer {_token()}"}

    response = TestClient(main.app).get("/dashboard-overview?range=all", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "summary", "categories", "trend", "insights", "transactions",
        "transactions_total", "available_categories", "needs_categorization_count",
        "account_currency", "coverage", "forecast", "anomalies",
    }
    assert body["account_currency"] == "INR"
    assert body["forecast"]["currency"] == "Confirmed account currency: INR. No conversion is performed."
    assert body["summary"]["total_income"] == 1000
    assert len(body["transactions"]) == 2
    assert all(set(tx) == {"date", "description", "amount", "category"} for tx in body["transactions"])
    assert all("categorization_explanation" not in tx for tx in body["transactions"])
    assert all("id" not in tx and "needs_categorization" not in tx for tx in body["transactions"])
    assert body["transactions_total"] == 2
    assert body["needs_categorization_count"] == 1
    assert body["coverage"]["complete_months"] == ["2026-01"]
    assert body["available_categories"] == list(main.SUPPORTED_CATEGORIES)
    assert len(body["available_categories"]) == 19
    assert "research_evaluation" not in body
    assert connection_factory.call_count == 1
    assert auth_cursor.execute.call_args.args[1] == (73,)
    assert query_cursor.execute.call_count == 3
    tx_sql, tx_params = query_cursor.execute.call_args_list[0].args
    cov_sql, cov_params = query_cursor.execute.call_args_list[1].args
    currency_sql, currency_params = query_cursor.execute.call_args_list[2].args
    assert "WHERE user_id = %s" in tx_sql and "ORDER BY date DESC, id DESC" in tx_sql and tx_params == (73,)
    assert "user_statement_coverage" in cov_sql and "WHERE user_id = %s" in cov_sql and cov_params == (73,)
    assert "account_currency" in currency_sql and "WHERE id = %s" in currency_sql and currency_params == (73,)
    assert query_cursor.fetchall.call_count == 2
    assert query_cursor.fetchone.call_count == 1
    conn.close.assert_called_once()


def test_dashboard_overview_rejects_unauthenticated_request_without_database_access(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    connection_factory = MagicMock(side_effect=AssertionError("unexpected connection"))
    monkeypatch.setattr(main, "get_db_connection", connection_factory)

    response = TestClient(main.app).get("/dashboard-overview")

    assert response.status_code == 401
    connection_factory.assert_not_called()


def test_dashboard_initial_load_uses_one_authenticated_overview_request(monkeypatch):
    calls = []
    payload = {
        "summary": {"total": 75, "total_expense": 25, "total_income": 100, "savings_percent": 75},
        "categories": [{"category": "Food", "total": 25}],
        "trend": [{"month": "Jan-26", "total": 75, "income": 100, "expenses": 25}],
        "insights": {"insights": ["Synthetic overview insight"]},
        "transactions": [{"date": "2026-01-01", "description": "Cafe", "amount": -25, "category": "Food"}],
        "transactions_total": 1,
        "available_categories": ["Food"],
        "forecast": {},
        "anomalies": {},
    }

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "synthetic@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: payload, text="")

    monkeypatch.setattr(requests, "get", fake_get)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 73
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)

    overview_calls = [call for call in calls if call[0].endswith("/dashboard-overview")]
    profile_calls = [call for call in calls if call[0].endswith("/me")]
    assert len(overview_calls) == len(profile_calls) == 1
    assert overview_calls[0][1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    assert overview_calls[0][1]["params"] == {"range": "all"}
    assert profile_calls[0][1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics["Total income"] == "100.00 units"
    assert metrics["Total expenses"] == "25.00 units"
    assert metrics["Net transaction flow"] == "75.00 units"
    assert metrics["Savings percentage"] == "75.0%"
    assert "Total Balance" not in metrics
    assert "Admin Portal" not in app.radio(key="workspace_page").options
    recent_table = app.dataframe[0].value
    assert list(recent_table.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert "categorization_explanation" not in recent_table.columns


def test_overview_recent_transactions_table_excludes_extra_explanation_field(monkeypatch):
    payload = {
        "summary": {"total": 75, "total_expense": 25, "total_income": 100, "savings_percent": 75},
        "categories": [{"category": "Food", "total": 25}],
        "trend": [{"month": "Jan-26", "total": 75, "income": 100, "expenses": 25}],
        "insights": {"insights": ["Synthetic overview insight"]},
        "transactions": [
            {
                "date": "2026-01-01",
                "description": "Cafe",
                "amount": -25,
                "category": "Food",
                "categorization_explanation": None,
            }
        ],
        "transactions_total": 1,
        "available_categories": ["Food"],
        "forecast": {},
        "anomalies": {},
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"id": 73, "name": "Synthetic User", "email": "synthetic@example.com", "role": "user", "is_active": True},
                text="",
            )
        return SimpleNamespace(status_code=200, json=lambda: payload, text="")

    monkeypatch.setattr(requests, "get", fake_get)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 73
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)

    recent_table = app.dataframe[0].value
    assert list(recent_table.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert "categorization_explanation" not in recent_table.columns


def test_transactions_page_uses_bearer_search_category_and_bounded_pages(monkeypatch):
    calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": ["Food"], "forecast": {}, "anomalies": {},
    }

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "synthetic@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(
            status_code=200,
            json=lambda: [{
                "date": "2026-01-02",
                "description": "Cafe",
                "amount": -5,
                "category": "Food",
                "categorization_explanation": {
                    "assigned_category": "Food",
                    "explanation_method": "keyword_rule",
                    "matched_keyword": "CAFE",
                    "matched_rule": "Food category rule",
                    "explanation": "Assigned Food using the Food category rule; the description matched the keyword 'CAFE'.",
                    "basis": "The explanation is derived by applying the current categorization rules. The rule version used when historical rows were stored is not recorded.",
                },
            }],
            headers={"X-Has-More": "true"},
        )

    monkeypatch.setattr(requests, "get", fake_get)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 73
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)

    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)
    app.text_input(key="transaction_search").set_value("cafe")
    app.selectbox(key="transaction_category").set_value("Food")
    app.run(timeout=20)

    transaction_request = next(call for call in reversed(calls) if call[0].endswith("/transactions"))
    assert transaction_request[1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    assert transaction_request[1]["params"] == {"limit": 100, "offset": 0, "search": "cafe", "category": "Food"}
    assert any("More results are available" in item.value for item in app.caption)
    transaction_table = app.dataframe[0].value
    assert list(transaction_table.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert "categorization_explanation" not in transaction_table.columns
    assert any("matched the keyword 'CAFE'" in item.value for item in app.markdown)
    assert any(item.value == "Keyword rule" for item in app.caption)
    page_text = " ".join(item.value for item in list(app.markdown) + list(app.caption))
    assert not any(term in page_text.lower() for term in ("lime", "naive bayes", "logistic regression", "surrogate"))
    app.button(key="prepare_all_export").click().run(timeout=20)
    exported_csv = app.session_state["filtered_export_csv"].decode("utf-8")
    assert exported_csv.splitlines()[0] == "date,description,amount,category"
    assert "categorization_explanation" not in exported_csv
    assert "Category explanation" not in exported_csv


def test_import_page_previews_then_submits_append_with_authentication(monkeypatch):
    upload_calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": [], "forecast": {}, "anomalies": {},
    }
    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "synthetic@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")
    monkeypatch.setattr(requests, "get", fake_get)

    def fake_post(url, **kwargs):
        upload_calls.append((url, kwargs))
        if kwargs.get("data", {}).get("preview_only") == "true":
            result = {
                "status": "preview", "rows_detected": 1, "rows_valid": 1,
                "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
                "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
                "total_expenses": 5, "account_currency": "INR",
                "currency_confirmation_required": False,
                "invalid_rows": [], "duplicate_candidates": [],
                "transactions": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5}],
            }
        else:
            result = {"status": "success", "rows_loaded": 1, "rows_skipped": 0}
        return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})

    monkeypatch.setattr(requests, "post", fake_post)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 73
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)
    assert {file_type.lstrip(".") for file_type in app.file_uploader(key="statement_upload").proto.type} == {
        "csv", "xls", "xlsx", "tsv", "html", "htm", "pdf"
    }
    content = b"Date,Description,Amount\n2026-01-01,Cafe,-5\n"
    app.file_uploader(key="statement_upload").set_value(("synthetic.csv", content, "text/csv"))
    app.run(timeout=20)
    digest = hashlib.sha256(content).hexdigest()[:12]
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    assert len(upload_calls) == 1
    assert upload_calls[0][0].endswith("/upload")
    assert upload_calls[0][1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    assert upload_calls[0][1]["data"]["mode"] == "append"
    assert upload_calls[0][1]["data"]["preview_only"] == "true"
    import_button = app.button(key=f"import_statement_{digest}_append")
    # Import remains disabled until explicit statement coverage dates are confirmed.
    assert import_button.disabled
    app.date_input(key=f"coverage_start_{digest}_append").set_value(date(2026, 1, 1))
    app.date_input(key=f"coverage_end_{digest}_append").set_value(date(2026, 1, 31))
    app.run(timeout=20)
    import_button = app.button(key=f"import_statement_{digest}_append")
    assert not import_button.disabled
    import_button.click().run(timeout=20)
    assert len(upload_calls) == 2
    assert upload_calls[1][1]["data"]["preview_only"] == "false"
    assert upload_calls[1][1]["data"]["confirm_inr"] == "false"
    assert upload_calls[1][1]["data"]["coverage_start"] == "2026-01-01"
    assert upload_calls[1][1]["data"]["coverage_end"] == "2026-01-31"
    assert any("1 transaction(s) imported using Append mode." in item.value for item in app.success)
    assert any("already imported in this session" in item.value for item in app.info)
    assert app.session_state["statement_preview"] is None
    assert app.session_state["statement_preview_key"] is None
    assert app.session_state["statement_review_payload"] is None
    assert app.session_state["statement_reviewed_signature"] is None
    assert app.session_state["upload_notice"] is None
    assert app.session_state["processed_upload_key"][:3] == (73, "synthetic.csv", hashlib.sha256(content).hexdigest())
    # Re-rendering Import Statements re-instantiates the radio at its safe default.
    assert app.radio(key="statement_import_mode").value == "Append to existing history"


def test_import_page_never_fabricates_inr_consent_and_fails_closed(monkeypatch):
    upload_calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": [], "forecast": {}, "anomalies": {},
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 74, "name": "Synthetic User", "email": "synthetic@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    def fake_post(url, **kwargs):
        upload_calls.append((url, kwargs))
        if kwargs.get("data", {}).get("preview_only") == "true":
            result = {
                "status": "preview", "rows_detected": 1, "rows_valid": 1,
                "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
                "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
                "total_expenses": 5, "account_currency": "INR",
                "currency_confirmation_required": False,
                "invalid_rows": [], "duplicate_candidates": [],
                "transactions": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5}],
            }
            return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})
        # Simulate another tab leaving account currency NULL between preview and commit.
        return SimpleNamespace(
            status_code=422,
            json=lambda: {"detail": "Confirm the statement and, for Append, existing account history are INR. No currency conversion is performed."},
            text="",
            headers={},
        )

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 74
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)
    content = b"Date,Description,Amount (INR)\n2026-01-01,Cafe,-5\n"
    digest = hashlib.sha256(content).hexdigest()[:12]
    app.file_uploader(key="statement_upload").set_value(("inr.csv", content, "text/csv"))
    app.run(timeout=20)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    app.date_input(key=f"coverage_start_{digest}_append").set_value(date(2026, 1, 1))
    app.date_input(key=f"coverage_end_{digest}_append").set_value(date(2026, 1, 31))
    app.run(timeout=20)
    assert not any(checkbox.key == f"confirm_inr_{digest}_append" for checkbox in app.checkbox)
    app.button(key=f"import_statement_{digest}_append").click().run(timeout=20)
    assert len(upload_calls) == 2
    assert upload_calls[1][1]["data"]["confirm_inr"] == "false"
    assert any("Confirm the statement" in item.value for item in app.error)

    # If currency_confirmation_required is omitted, UI must fail closed and require explicit interaction.
    def fake_post_missing_flag(url, **kwargs):
        result = {
            "status": "preview", "rows_detected": 1, "rows_valid": 1,
            "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
            "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
            "total_expenses": 5,
            "invalid_rows": [], "duplicate_candidates": [],
            "transactions": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5}],
        }
        return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})

    monkeypatch.setattr(requests, "post", fake_post_missing_flag)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    assert app.button(key=f"import_statement_{digest}_append").disabled
    assert any(checkbox.key == f"confirm_inr_{digest}_append" for checkbox in app.checkbox)

    # Even if currency_confirmation_required were falsely False, NULL account_currency must fail closed.
    def fake_post_null_currency(url, **kwargs):
        result = {
            "status": "preview", "rows_detected": 1, "rows_valid": 1,
            "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
            "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
            "total_expenses": 5, "account_currency": None,
            "currency_confirmation_required": False,
            "invalid_rows": [], "duplicate_candidates": [],
            "transactions": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5}],
        }
        return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})

    monkeypatch.setattr(requests, "post", fake_post_null_currency)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    assert app.button(key=f"import_statement_{digest}_append").disabled
    assert any(checkbox.key == f"confirm_inr_{digest}_append" for checkbox in app.checkbox)
    assert any("5.00 units" in metric.value for metric in app.metric)


def test_import_page_persists_inr_confirmation_across_revalidate_and_shows_notice(monkeypatch):
    upload_calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": [], "forecast": {}, "anomalies": {},
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 88, "name": "Legacy User", "email": "l@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    def fake_post(url, **kwargs):
        data = kwargs.get("data", {})
        upload_calls.append(data)
        if data.get("preview_only") == "true":
            result = {
                "status": "preview", "rows_detected": 1, "rows_valid": 1,
                "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
                "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
                "total_expenses": 5, "account_currency": None,
                "currency_confirmation_required": True,
                "invalid_rows": [],
                "duplicate_candidates": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5, "reason": "Match"}],
                "transactions": [{"row_number": 2, "date": "2026-01-01", "description": "Cafe", "amount": -5}],
            }
        else:
            result = {"status": "success", "rows_loaded": 1, "account_currency": "INR", "currency_persisted": True}
        return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 88
    app.session_state["user_name"] = "Legacy User"
    app.session_state["access_token"] = "legacy-token"
    app.run(timeout=20)
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)
    content = b"Date,Description,Amount\n2026-01-01,Cafe,-5\n"
    digest = hashlib.sha256(content).hexdigest()[:12]
    app.file_uploader(key="statement_upload").set_value(("legacy.csv", content, "text/csv"))
    app.run(timeout=20)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    app.date_input(key=f"coverage_start_{digest}_append").set_value(date(2026, 1, 1))
    app.date_input(key=f"coverage_end_{digest}_append").set_value(date(2026, 1, 31))
    app.checkbox(key=f"confirm_inr_{digest}_append").set_value(True)
    app.run(timeout=20)
    app.button(key=f"revalidate_statement_{digest}_append").click().run(timeout=20)
    # Confirmation choice stays checked after repeated preview/revalidate.
    assert app.checkbox(key=f"confirm_inr_{digest}_append").value is True
    assert not app.button(key=f"import_statement_{digest}_append").disabled
    app.button(key=f"import_statement_{digest}_append").click().run(timeout=20)
    assert upload_calls[-1]["confirm_inr"] == "true"
    assert any("Account currency confirmed as INR." in item.value for item in app.success)


def test_import_page_clears_statement_state_on_logout_and_account_change(monkeypatch):
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": [], "forecast": {}, "anomalies": {},
    }
    active_user = {"id": 81, "name": "User One"}

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": active_user["id"], "name": active_user["name"], "email": "u@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(
        requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(status_code=200, json=lambda: {"message": "ok"}, text="", headers={}),
    )

    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 81
    app.session_state["user_name"] = "User One"
    app.session_state["access_token"] = "token-user-1"
    app.session_state["statement_preview"] = {"rows_detected": 1, "transactions": [{"description": "User 1 private"}]}
    app.session_state["statement_preview_key"] = (81, "private.csv", "abc", "replace")
    app.session_state["statement_review_payload"] = {"corrections": {"2": {"date": "2026-01-01"}}, "exclude_invalid_rows": [], "exclude_duplicate_rows": []}
    app.session_state["statement_reviewed_signature"] = "sig-1"
    app.session_state["processed_upload_key"] = (81, "private.csv", "abc", "replace")
    app.session_state["upload_notice"] = "Private notice"
    app.run(timeout=20)

    # First run assigns owner 81 and wipes stale pre-owner statement state.
    assert app.session_state["statement_preview"] is None
    assert app.session_state["upload_notice"] is None

    # Populate state for owner 81, then switch authenticated account to user 82.
    app.session_state["statement_preview"] = {"rows_detected": 1, "transactions": [{"description": "User 1 secret"}]}
    app.session_state["statement_preview_key"] = (81, "secret.csv", "xyz", "append")
    app.session_state["statement_review_payload"] = {"corrections": {}, "exclude_invalid_rows": [2], "exclude_duplicate_rows": []}
    app.session_state["statement_reviewed_signature"] = "sig-secret"
    app.session_state["upload_notice"] = "Secret notice"
    app.session_state["processed_upload_key"] = (81, "secret.csv", "xyz", "append")
    active_user["id"] = 82
    active_user["name"] = "User Two"
    app.session_state["access_token"] = "token-user-2"
    app.run(timeout=20)
    assert app.session_state["user_id"] == 82
    assert app.session_state["logged_in"] is True
    assert app.session_state["statement_preview"] is None
    assert app.session_state["statement_preview_key"] is None
    assert app.session_state["statement_review_payload"] is None
    assert app.session_state["statement_reviewed_signature"] is None
    assert app.session_state["processed_upload_key"] is None
    assert app.session_state["upload_notice"] is None

    # Repopulate and verify logout clears everything including statement_import_mode.
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)
    app.radio(key="statement_import_mode").set_value("Replace all history")
    app.session_state["statement_preview"] = {"rows_detected": 1}
    app.session_state["upload_notice"] = "Old notice"
    app.run(timeout=20)
    app.button(key="_logout_button").click().run(timeout=20)
    assert app.session_state["logged_in"] is False
    assert app.session_state["statement_preview"] is None
    assert app.session_state["statement_preview_key"] is None
    assert app.session_state["statement_review_payload"] is None
    assert app.session_state["statement_reviewed_signature"] is None
    assert app.session_state["processed_upload_key"] is None
    assert app.session_state["upload_notice"] is None
    assert "statement_import_mode" not in app.session_state


def test_import_page_removes_reverted_invalid_row_correction(monkeypatch):
    upload_calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0,
        "available_categories": [], "forecast": {}, "anomalies": {},
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 83, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    def fake_post(url, **kwargs):
        upload_calls.append(kwargs.get("data", {}))
        result = {
            "status": "preview", "rows_detected": 1, "rows_valid": 0,
            "rows_invalid": 1, "rows_corrected": 0, "rows_excluded": 0,
            "rows_accepted": 0, "rows_skipped": 1, "total_income": 0,
            "total_expenses": 0, "currency_confirmation_required": True,
            "invalid_rows": [{
                "row_number": 2,
                "date": "bad-date",
                "description": "Cafe",
                "amount": "-5.00",
                "original": {"date": "bad-date", "description": "Cafe", "amount": "-5.00"},
                "reason": "Date is missing or not recognized.",
            }],
            "duplicate_candidates": [],
            "transactions": [],
        }
        return SimpleNamespace(status_code=200, json=lambda: result, text="", headers={})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 83
    app.session_state["user_name"] = "Synthetic User"
    app.session_state["access_token"] = "synthetic-token"
    app.run(timeout=20)
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)
    content = b"Date,Description,Amount\nbad-date,Cafe,-5.00\n"
    digest = hashlib.sha256(content).hexdigest()[:12]
    app.file_uploader(key="statement_upload").set_value(("bad.csv", content, "text/csv"))
    app.run(timeout=20)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)

    # Simulate an existing pending correction for row 2 whose edited cell is restored to the original baseline.
    app.session_state["statement_review_payload"] = {
        "corrections": {"2": {"date": "2026-05-02"}},
        "exclude_invalid_rows": [],
        "exclude_duplicate_rows": [],
    }
    app.run(timeout=20)
    app.button(key=f"revalidate_statement_{digest}_append").click().run(timeout=20)
    assert upload_calls[-1]["corrections_json"] == "{}"


def test_admin_portal_navigation_and_read_only_views_use_authenticated_api(monkeypatch):
    calls = []
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [], "trend": [], "insights": {"insights": []},
        "transactions": [], "transactions_total": 0, "available_categories": [],
        "forecast": {}, "anomalies": {},
    }

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/me"):
            payload = {"id": 73, "name": "Synthetic Admin", "email": "admin@example.com", "role": "admin", "is_active": True}
        elif url.endswith("/dashboard-overview"):
            payload = overview
        elif url.endswith("/admin/overview"):
            payload = {"total_users": 4, "active_users": 3, "inactive_users": 1, "admin_users": 1, "total_transactions": 20}
        else:
            payload = {"users": [{"id": 4, "name": "Synthetic User", "email": "user@example.com", "role": "user", "is_active": True}], "total": 1, "limit": 25, "offset": 0}
        return SimpleNamespace(status_code=200, json=lambda: payload, text="", headers={})

    monkeypatch.setattr(requests, "get", fake_get)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = 73
    app.session_state["user_name"] = "Synthetic Admin"
    app.session_state["access_token"] = "synthetic-admin-token"
    app.run(timeout=20)

    navigation = app.radio(key="workspace_page")
    assert "Admin Portal" in navigation.options
    navigation.set_value("Admin Portal")
    app.run(timeout=20)
    assert any(call[0].endswith("/admin/overview") for call in calls)
    assert {metric.label for metric in app.metric}.issuperset({"Users", "Active users", "Inactive users", "Transactions"})

    app.radio(key="admin_portal_view").set_value("User Management")
    app.run(timeout=20)
    user_call = next(call for call in reversed(calls) if call[0].endswith("/admin/users"))
    assert user_call[1]["headers"] == {"Authorization": "Bearer synthetic-admin-token"}
    assert not any("Deactivate" in button.label or "Change role" in button.label for button in app.button)


def _base_overview(needs_count=0, transactions=None):
    return {
        "summary": {"total": 75, "total_expense": 25, "total_income": 100, "savings_percent": 75},
        "categories": [{"category": "Food", "total": 25}],
        "trend": [{"month": "Jan-26", "total": 75, "income": 100, "expenses": 25}],
        "insights": {"insights": ["Synthetic insight"]},
        "transactions": (
            transactions
            if transactions is not None
            else [{"date": "2026-01-01", "description": "Cafe", "amount": -25, "category": "Food"}]
        ),
        "transactions_total": len(transactions) if transactions is not None else 1,
        "available_categories": list(main.SUPPORTED_CATEGORIES),
        "needs_categorization_count": needs_count,
        "forecast": {},
        "anomalies": {},
    }


def _authenticated_app(monkeypatch, get_fn, *, user_id=73, name="Synthetic User", token="synthetic-token"):
    monkeypatch.setattr(requests, "get", get_fn)
    app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app.session_state["logged_in"] = True
    app.session_state["user_id"] = user_id
    app.session_state["user_name"] = name
    app.session_state["access_token"] = token
    app.run(timeout=20)
    return app


def test_overview_shows_needs_categorization_banner_and_navigates_to_transactions(monkeypatch):
    overview = _base_overview(needs_count=3)

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: [], headers={"X-Has-More": "false"}, text="")

    app = _authenticated_app(monkeypatch, fake_get)
    assert any("3 transaction(s) need categorization review." in w.value for w in app.warning)
    recent_table = app.dataframe[0].value
    assert list(recent_table.columns) == ["Date", "Description", "Amount (imported units)", "Category"]

    app.button(key="overview_review_transactions").click().run(timeout=20)
    assert app.radio(key="workspace_page").value == "Transactions"


def test_transactions_review_queue_saves_manual_category_remember_and_apply_matching(monkeypatch):
    put_calls = []
    overview = _base_overview(needs_count=1)
    rows = [
        {
            "id": 101,
            "date": "2026-01-05",
            "description": "<script>alert(1)</script> MYSTERY SHOP",
            "amount": -42.5,
            "category": "Others",
            "needs_categorization": True,
            "categorization_explanation": {
                "explanation_method": "fallback",
                "explanation": "No configured keyword rule or saved merchant rule matched this description; assigned to Others for review.",
                "basis": "Derived from recorded source.",
            },
        }
    ]

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: rows, headers={"X-Has-More": "false"}, text="")

    def fake_put(url, **kwargs):
        put_calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "status": "success",
                "transaction_id": 101,
                "category": kwargs["json"]["category"],
                "transactions_updated": 2,
                "merchant_rule_saved": kwargs["json"]["remember_merchant"],
            },
            text="",
        )

    monkeypatch.setattr(requests, "put", fake_put)
    app = _authenticated_app(monkeypatch, fake_get)
    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)

    # Description is HTML-escaped when rendered in the review card.
    assert any("&lt;script&gt;alert(1)&lt;/script&gt;" in item.value for item in app.markdown)
    selector = app.selectbox(key="manual_category_101")
    assert selector.options == ["Choose a category..."] + list(main.SUPPORTED_CATEGORIES)
    assert app.button(key="save_category_101").disabled is True

    app.session_state["filtered_export_csv"] = b"stale"
    selector.set_value("Groceries")
    app.checkbox(key="remember_merchant_101").set_value(True)
    app.checkbox(key="apply_matching_101").set_value(True)
    app.run(timeout=20)
    app.button(key="save_category_101").click().run(timeout=20)

    assert len(put_calls) == 1
    assert put_calls[0][0].endswith("/transactions/101/category")
    assert put_calls[0][1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    assert put_calls[0][1]["json"] == {
        "category": "Groceries",
        "remember_merchant": True,
        "apply_to_matching": True,
    }
    assert app.session_state["filtered_export_csv"] is None
    assert any("Category updated for 2 transaction(s)." in item.value for item in app.success)
    assert any("Merchant rule saved for future imports." in item.value for item in app.success)

    # Backend 409 error feedback displays cleanly.
    monkeypatch.setattr(
        requests,
        "put",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=409,
            json=lambda: {"detail": "This transaction is already categorized and cannot be bulk-reassigned"},
            text="",
        ),
    )
    app.selectbox(key="manual_category_101").set_value("Food")
    app.run(timeout=20)
    app.button(key="save_category_101").click().run(timeout=20)
    assert any("already categorized" in item.value for item in app.error)


def test_transactions_all_rows_needing_review_keeps_four_columns_and_numeric_csv_exports(monkeypatch):
    overview = _base_overview(needs_count=2)
    rows = [
        {"id": 1, "date": "2026-01-02", "description": "MYSTERY ONE", "amount": -12.5, "category": "Others", "needs_categorization": True, "categorization_explanation": {"explanation_method": "fallback", "explanation": "Needs review."}},
        {"id": 2, "date": "2026-01-01", "description": "MYSTERY TWO", "amount": 500.0, "category": "Others", "needs_categorization": True, "categorization_explanation": {"explanation_method": "fallback", "explanation": "Needs review."}},
    ]

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: rows, headers={"X-Has-More": "false"}, text="")

    app = _authenticated_app(monkeypatch, fake_get)
    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)

    table = app.dataframe[0].value
    assert list(table.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert len(table) == 2
    assert any(btn.label == "Export current page as CSV" for btn in app.get("download_button")) or "Export current page as CSV" in str([el.proto.label for el in app.get("download_button")])
    page_download = app.get("download_button")[0]
    assert page_download.proto.label == "Export current page as CSV"

    app.button(key="prepare_all_export").click().run(timeout=20)
    exported_csv = app.session_state["filtered_export_csv"].decode("utf-8")
    lines = exported_csv.splitlines()
    assert lines[0] == "date,description,amount,category"
    assert lines[1] == "2026-01-02,MYSTERY ONE,-12.5,Others"
    assert lines[2] == "2026-01-01,MYSTERY TWO,500.0,Others"
    assert "needs_categorization" not in exported_csv
    assert "categorization_explanation" not in exported_csv


def test_transactions_explanation_expander_renders_all_five_provenance_states(monkeypatch):
    overview = _base_overview(needs_count=1)
    rows = [
        {"id": 1, "date": "2026-01-05", "description": "FOOD MART", "amount": -10, "category": "Food", "needs_categorization": False, "categorization_explanation": {"explanation_method": "keyword_rule", "explanation": "Matched keyword 'FOOD'.", "basis": "Rule basis."}},
        {"id": 2, "date": "2026-01-04", "description": "UPI NETFLIX", "amount": -20, "category": "Food", "needs_categorization": False, "categorization_explanation": {"explanation_method": "merchant_rule", "explanation": "Assigned Food using your saved merchant rule (Netflix).", "basis": "Merchant basis."}},
        {"id": 3, "date": "2026-01-03", "description": "AMAZON BUY", "amount": -30, "category": "Food", "needs_categorization": False, "categorization_explanation": {"explanation_method": "manual", "explanation": "Assigned Food manually for this transaction.", "basis": "Manual basis."}},
        {"id": 4, "date": "2026-01-02", "description": "XYZ SHOP", "amount": -40, "category": "Others", "needs_categorization": True, "categorization_explanation": {"explanation_method": "fallback", "explanation": "Assigned to Others for review.", "basis": "Fallback basis."}},
        {"id": 5, "date": "2026-01-01", "description": "LEGACY TX", "amount": -50, "category": "Food", "needs_categorization": False, "categorization_explanation": {"explanation_method": "unavailable", "explanation": "No categorization provenance was recorded.", "basis": "Provenance basis."}},
    ]

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: rows, headers={"X-Has-More": "false"}, text="")

    app = _authenticated_app(monkeypatch, fake_get)
    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)

    exp_key = next(
        sb.key for sb in app.selectbox
        if str(sb.key).startswith("transaction_explanation_row_")
    )
    expected = [
        (0, "Keyword rule", "Matched keyword 'FOOD'."),
        (1, "Merchant rule", "saved merchant rule (Netflix)"),
        (2, "Manual assignment", "Assigned Food manually"),
        (3, "Needs review (fallback)", "Assigned to Others for review."),
        (4, "Historical rationale unavailable", "No categorization provenance was recorded."),
    ]
    for idx, label, message_part in expected:
        app.selectbox(key=exp_key).set_value(idx)
        app.run(timeout=20)
        assert any(c.value == label for c in app.caption)
        assert any(message_part in m.value for m in app.markdown)


def test_settings_merchant_rules_edit_delete_confirmation_and_state_cleanup(monkeypatch):
    put_calls, delete_calls = [], []
    active_user = {"id": 73, "name": "User One"}
    overview = _base_overview(needs_count=0)
    rules = [{"id": 9, "merchant": "RS Enterprises", "normalized_merchant": "rs enterprises", "category": "Shopping"}]

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": active_user["id"], "name": active_user["name"], "email": "u@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        if url.endswith("/merchant-rules"):
            return SimpleNamespace(status_code=200, json=lambda: rules, text="")
        return SimpleNamespace(status_code=200, json=lambda: [], headers={"X-Has-More": "false"}, text="")

    def fake_put(url, **kwargs):
        put_calls.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {"status": "success"}, text="")

    def fake_delete(url, **kwargs):
        delete_calls.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {"message": "Merchant rule deleted"}, text="")

    monkeypatch.setattr(requests, "put", fake_put)
    monkeypatch.setattr(requests, "delete", fake_delete)
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: SimpleNamespace(status_code=200, json=lambda: {"message": "ok"}, text=""))

    app = _authenticated_app(monkeypatch, fake_get)
    app.radio(key="workspace_page").set_value("Settings")
    app.run(timeout=20)

    assert any("RS Enterprises" in m.value for m in app.markdown)
    assert any("future imports only" in c.value for c in app.caption)
    assert app.selectbox(key="merchant_rule_category_9").options == list(main.SUPPORTED_CATEGORIES)
    assert app.button(key="merchant_rule_delete_9").disabled is True

    app.selectbox(key="merchant_rule_category_9").set_value("Utilities")
    app.run(timeout=20)
    app.button(key="merchant_rule_save_9").click().run(timeout=20)
    assert put_calls[0][0].endswith("/merchant-rules/9")
    assert put_calls[0][1]["json"] == {"category": "Utilities"}
    assert any("future imports only" in s.value for s in app.success)

    app.checkbox(key="merchant_rule_confirm_delete_9").set_value(True)
    app.run(timeout=20)
    assert app.button(key="merchant_rule_delete_9").disabled is False
    app.button(key="merchant_rule_delete_9").click().run(timeout=20)
    assert delete_calls[0][0].endswith("/merchant-rules/9")
    assert any("Historical transactions were not changed." in s.value for s in app.success)

    # Account switch clears categorization widget keys and pending navigation.
    app.session_state["manual_category_1"] = "Food"
    app.session_state["remember_merchant_1"] = True
    app.session_state["apply_matching_1"] = True
    app.session_state["merchant_rule_category_99"] = "Rent"
    app.session_state["transaction_explanation_row_abc"] = 0
    app.session_state["_pending_workspace_page"] = "Transactions"
    active_user["id"] = 74
    active_user["name"] = "User Two"
    app.session_state["access_token"] = "token-user-2"
    app.run(timeout=20)
    for stale_key in (
        "manual_category_1",
        "remember_merchant_1",
        "apply_matching_1",
        "merchant_rule_category_99",
        "transaction_explanation_row_abc",
        "_pending_workspace_page",
    ):
        assert stale_key not in app.session_state

    # Logout also clears categorization widget keys.
    app.session_state["manual_category_2"] = "Food"
    app.session_state["merchant_rule_confirm_delete_2"] = True
    app.run(timeout=20)
    app.button(key="_logout_button").click().run(timeout=20)
    assert app.session_state["logged_in"] is False
    assert "manual_category_2" not in app.session_state
    assert "merchant_rule_confirm_delete_2" not in app.session_state


def test_overview_and_forecast_display_coverage_warnings_and_insufficient_categories(monkeypatch):
    overview = _base_overview(needs_count=0)
    overview["coverage"] = {
        "has_coverage": True,
        "complete_months": ["2026-01", "2026-03"],
        "partial_months": ["2026-02"],
        "uncovered_months": ["2026-04"],
        "trailing_consecutive_complete_months": ["2026-03"],
        "months": [
            {"month": "2026-01", "status": "complete"},
            {"month": "2026-02", "status": "partial"},
            {"month": "2026-03", "status": "complete"},
            {"month": "2026-04", "status": "uncovered"},
        ],
    }
    overview["forecast"] = {
        "available": False,
        "horizon_months": 1,
        "history_months": 1,
        "history_transactions": 2,
        "historical_actuals": [
            {"month": "2026-01", "total": 100.0, "transactions": 1, "coverage_status": "complete"},
            {"month": "2026-02", "total": 50.0, "transactions": 1, "coverage_status": "partial"},
            {"month": "2026-03", "total": 0.0, "transactions": 0, "coverage_status": "complete"},
            {"month": "2026-04", "total": None, "transactions": 0, "coverage_status": "uncovered"},
        ],
        "coverage": overview["coverage"],
        "currency": "Unknown; amounts are shown in imported units.",
        "reason": "A forecast needs at least 3 consecutive complete calendar months of confirmed statement coverage; 1 available.",
        "evaluation": {"available": False, "reason": "At least 2 held-out months are required."},
    }
    overview["anomalies"] = {
        "flags": [],
        "minimum_history": 3,
        "label": "Possible unusual spending only; flags are not confirmed fraud.",
        "sparse_history_message": "At least 3 earlier same-category transactions are required before a flag can be considered.",
        "assessed_categories": [],
        "insufficient_history_categories": ["Food", "Shopping"],
        "assessment_complete": False,
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    app = _authenticated_app(monkeypatch, fake_get)
    assert any("Partial: 2026-02" in w.value and "Uncovered: 2026-04" in w.value for w in app.warning)

    app.radio(key="workspace_page").set_value("Forecast & Alerts")
    app.run(timeout=20)
    assert any("3 consecutive complete calendar months" in info.value for info in app.info)
    metric_map = {m.label: m.value for m in app.metric}
    assert metric_map["Complete months"] == "2"
    assert metric_map["Partial months"] == "1"
    assert metric_map["Uncovered months"] == "1"
    assert metric_map["Consecutive complete"] == "1"

    app.radio(key="forecast_alert_view").set_value("Unusual spending")
    app.run(timeout=20)
    assert any("Food, Shopping" in w.value for w in app.warning)
    assert any("No category currently has enough earlier expense transactions" in info.value for info in app.info)


def test_import_page_zero_transaction_coverage_and_extracted_metadata(monkeypatch):
    post_calls = []
    overview = _base_overview(needs_count=0)

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 79, "name": "Synthetic User", "email": "s@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    def fake_post(url, **kwargs):
        post_calls.append((url, kwargs))
        if url.endswith("/statement-coverage"):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"status": "recorded", "period_start": "2026-02-01", "period_end": "2026-02-28", "source": "user_confirmed"},
                text="",
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "status": "preview", "rows_detected": 1, "rows_valid": 1,
                "rows_invalid": 0, "rows_corrected": 0, "rows_excluded": 0,
                "rows_accepted": 1, "rows_skipped": 0, "total_income": 0,
                "total_expenses": 5, "account_currency": "INR",
                "currency_confirmation_required": False,
                "statement_period_start": "2026-01-01",
                "statement_period_end": "2026-01-31",
                "statement_period_source": "extracted_metadata",
                "invalid_rows": [], "duplicate_candidates": [],
                "transactions": [{"row_number": 1, "date": "2026-01-10", "description": "Cafe", "amount": -5}],
            },
            text="",
            headers={},
        )

    monkeypatch.setattr(requests, "post", fake_post)
    app = _authenticated_app(monkeypatch, fake_get, user_id=79)
    app.radio(key="workspace_page").set_value("Import Statements")
    app.run(timeout=20)

    # Zero-transaction coverage submission
    app.date_input(key="zero_cov_start").set_value(date(2026, 2, 1))
    app.date_input(key="zero_cov_end").set_value(date(2026, 2, 28))
    app.checkbox(key="zero_cov_confirm").set_value(True)
    app.run(timeout=20)
    app.button(key="zero_cov_submit").click().run(timeout=20)
    assert post_calls[-1][0].endswith("/statement-coverage")
    assert post_calls[-1][1]["json"] == {
        "period_start": "2026-02-01",
        "period_end": "2026-02-28",
        "confirm_zero_transactions": True,
    }
    assert any("Zero-transaction statement coverage recorded" in s.value for s in app.success)

    # Extracted metadata pre-fills coverage inputs and enables Import immediately.
    content = b"%PDF-synthetic"
    digest = hashlib.sha256(content).hexdigest()[:12]
    app.file_uploader(key="statement_upload").set_value(("bank.pdf", content, "application/pdf"))
    app.run(timeout=20)
    app.button(key=f"preview_statement_{digest}").click().run(timeout=20)
    assert any("Detected statement period from metadata" in s.value for s in app.success)
    assert app.date_input(key=f"coverage_start_{digest}_append").value == date(2026, 1, 1)
    assert app.date_input(key=f"coverage_end_{digest}_append").value == date(2026, 1, 31)
    assert not app.button(key=f"import_statement_{digest}_append").disabled


def test_empty_overview_displays_unconfirmed_coverage_notice_without_zero_claim(monkeypatch):
    overview = {
        "summary": {"total": 0, "total_expense": 0, "total_income": 0, "savings_percent": 0},
        "categories": [],
        "trend": [],
        "insights": {"insights": []},
        "transactions": [],
        "transactions_total": 0,
        "available_categories": list(main.SUPPORTED_CATEGORIES),
        "needs_categorization_count": 0,
        "coverage": {"has_coverage": False, "complete_months": [], "partial_months": [], "uncovered_months": []},
        "forecast": {},
        "anomalies": {},
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 91, "name": "Empty User", "email": "e@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    app = _authenticated_app(monkeypatch, fake_get, user_id=91, name="Empty User")
    assert any("No transactions yet" in item.value for item in app.info)
    assert any("Statement coverage has not been confirmed yet" in item.value for item in app.info)
    assert any("not zero spending" in item.value for item in app.info)
    assert not app.metric


def test_forecast_figure_keeps_partial_and_missing_months_distinct_from_complete():
    # Execute only the helper function from dashboard.py without running the Streamlit script body.
    import pandas as pd
    import plotly.express as px

    source = DASHBOARD.read_text(encoding="utf-8")
    start = source.index("def build_forecast_figure(")
    end = source.index("\ndef show_forecast(")
    namespace = {"pd": pd, "px": px}
    exec(source[start:end], namespace)
    build_fig = namespace["build_forecast_figure"]

    fig = build_fig({
        "available": False,
        "historical_actuals": [
            {"month": "2026-08", "total": 400.0, "coverage_status": "complete"},
            {"month": "2026-09", "total": None, "coverage_status": "uncovered"},
            {"month": "2026-10", "total": 600.0, "coverage_status": "complete"},
            {"month": "2026-11", "total": 800.0, "coverage_status": "complete"},
            {"month": "2026-12", "total": 200.0, "coverage_status": "partial"},
        ],
    })
    traces_by_name = {trace.name: trace for trace in fig.data}
    complete = traces_by_name["Complete months (actuals)"]
    partial = traces_by_name["Partial months (incomplete)"]

    assert complete.connectgaps is False
    # Missing Sep and partial Dec are missing (NaN/None) in the complete line trace so no misleading line connects to them.
    assert [None if pd.isna(val) else float(val) for val in complete.y] == [400.0, None, 600.0, 800.0, None]
    assert list(complete.x) == ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    assert list(partial.x) == ["2026-12"]
    assert list(partial.y) == [200.0]
    assert partial.mode == "markers"
    assert partial.marker.symbol == "circle-open"
    assert list(fig.layout.xaxis.categoryarray) == ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    assert "coverage_status=%{customdata[0]}" in complete.hovertemplate
    assert "incomplete" in partial.hovertemplate


def test_login_and_signup_handle_connection_errors_without_traceback(monkeypatch):
    def unreachable(*_args, **_kwargs):
        raise requests.ConnectionError("API offline")

    monkeypatch.setattr(requests, "post", unreachable)
    login_app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    login_app.text_input(key="login_email").set_value("user@example.com")
    login_app.text_input(key="login_password").set_value("secret123")
    login_app.button(key="login_btn").click().run(timeout=20)
    assert not login_app.exception
    assert any("Could not reach the sign-in service" in err.value for err in login_app.error)

    # Start a fresh run because st.stop() after the login error halts tab 2 rendering.
    signup_app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    signup_app.text_input(key="signup_name").set_value("New User")
    signup_app.text_input(key="signup_email").set_value("new@example.com")
    signup_app.text_input(key="signup_password").set_value("secret123")
    signup_app.button(key="signup_btn").click().run(timeout=20)
    assert not signup_app.exception
    assert any("Could not reach the registration service" in err.value for err in signup_app.error)

    # Verify successful login and registration behavior remains intact.
    def fake_post(url, **_kwargs):
        if url.endswith("/signup"):
            return SimpleNamespace(status_code=200, json=lambda: {"status": "success", "user_id": 99}, text="")
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"status": "success", "user_id": 99, "name": "New User", "access_token": "tok-99"},
            text="",
        )

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **_kwargs: SimpleNamespace(
            status_code=200,
            json=(
                (lambda: {"id": 99, "name": "New User", "email": "new@example.com", "role": "user", "is_active": True})
                if url.endswith("/me")
                else (lambda: _base_overview())
            ),
            text="",
        ),
    )
    ok_app = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    ok_app.text_input(key="signup_name").set_value("New User")
    ok_app.text_input(key="signup_email").set_value("new@example.com")
    ok_app.text_input(key="signup_password").set_value("secret123")
    ok_app.button(key="signup_btn").click().run(timeout=20)
    assert any("Account created! Please sign in." in s.value for s in ok_app.success)
    ok_app.text_input(key="login_email").set_value("new@example.com")
    ok_app.text_input(key="login_password").set_value("secret123")
    ok_app.button(key="login_btn").click().run(timeout=20)
    assert ok_app.session_state["logged_in"] is True
    assert ok_app.session_state["user_id"] == 99


def test_account_currency_display_uses_persisted_inr_and_keeps_null_unknown(monkeypatch):
    rows = [(date(2026, 1, 5), "Salary", 1000, "Income", 1, False)]
    null_overview = main.build_dashboard_overview(rows, "all", account_currency=None)
    assert null_overview["account_currency"] is None
    assert "amount units" in null_overview["insights"]["insights"][0]
    assert null_overview["forecast"]["currency"].startswith("Unknown")

    inr_overview = main.build_dashboard_overview(rows, "all", account_currency="INR")
    assert inr_overview["account_currency"] == "INR"
    assert "INR" in inr_overview["insights"]["insights"][0]
    assert inr_overview["forecast"]["currency"] == "Confirmed account currency: INR. No conversion is performed."

    unsupported_overview = main.build_dashboard_overview(rows, "all", account_currency="USD")
    assert unsupported_overview["account_currency"] is None

    # UI check with confirmed INR.
    overview_inr = _base_overview(needs_count=0)
    overview_inr["account_currency"] = "INR"
    overview_inr["forecast"] = {
        "available": False,
        "horizon_months": 1,
        "history_months": 0,
        "history_transactions": 0,
        "currency": "Confirmed account currency: INR. No conversion is performed.",
        "reason": "Need 3 complete months.",
        "evaluation": {"available": False, "reason": "Insufficient holdouts."},
    }

    def fake_get_inr(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "INR User", "email": "u@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview_inr, text="")

    app = _authenticated_app(monkeypatch, fake_get_inr, name="INR User")
    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics["Total income"] == "100.00 INR"
    assert metrics["Total expenses"] == "25.00 INR"
    assert list(app.dataframe[0].value.columns) == ["Date", "Description", "Amount (INR)", "Category"]
    captions = [c.value for c in app.caption]
    assert any("User account · INR" in c for c in captions)
    assert any("INR (confirmed)" in c for c in captions)
    assert any("confirmed INR account currency" in c for c in captions)

    # UI check with unexpected non-INR value stays unknown ("units"), never hardcoded INR.
    overview_unknown = _base_overview(needs_count=0)
    overview_unknown["account_currency"] = "USD"

    def fake_get_unknown(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 75, "name": "Unknown User", "email": "u2@example.com", "role": "user", "is_active": True}, text="")
        return SimpleNamespace(status_code=200, json=lambda: overview_unknown, text="")

    app_unknown = _authenticated_app(monkeypatch, fake_get_unknown, user_id=75, name="Unknown User", token="tok-2")
    metrics_u = {metric.label: metric.value for metric in app_unknown.metric}
    assert metrics_u["Total income"] == "100.00 units"
    assert list(app_unknown.dataframe[0].value.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert any("currency not identified" in c.value for c in app_unknown.caption)


def test_date_period_filter_labels_clearly_separate_period_and_full_history(monkeypatch):
    overview = _base_overview(needs_count=2)
    overview["transactions_total"] = 5
    overview["coverage"] = {
        "has_coverage": True,
        "complete_months": ["2026-01"],
        "partial_months": [],
        "uncovered_months": [],
        "trailing_consecutive_complete_months": ["2026-01"],
    }
    overview["forecast"] = {
        "available": False,
        "horizon_months": 1,
        "history_months": 1,
        "history_transactions": 5,
        "coverage": overview["coverage"],
        "reason": "Need 3 complete months.",
        "evaluation": {"available": False, "reason": "Insufficient holdouts."},
    }
    overview["anomalies"] = {
        "flags": [],
        "label": "Possible unusual spending only; flags are not confirmed fraud.",
        "assessed_categories": [],
        "insufficient_history_categories": ["Food"],
        "sparse_history_message": "At least 3 earlier same-category transactions are required.",
    }

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Period User", "email": "p@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: [], headers={"X-Has-More": "false"}, text="")

    app = _authenticated_app(monkeypatch, fake_get, name="Period User")
    app.radio(key="date_filter").set_value("30d")
    app.run(timeout=20)
    assert any("2 transaction(s) need categorization review. Period: 30d." in w.value for w in app.warning)
    assert any("5 total imported transactions" in c.value for c in app.caption)
    assert any("full account history" in c.value for c in app.caption)

    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)
    assert any("5 total imported transactions in your account. Showing results for 30d" in c.value for c in app.caption)

    app.radio(key="workspace_page").set_value("Forecast & Alerts")
    app.run(timeout=20)
    assert any("always use your full imported account history" in c.value for c in app.caption)

    app.radio(key="forecast_alert_view").set_value("Unusual spending")
    app.run(timeout=20)
    captions = [c.value for c in app.caption]
    assert any("full imported expense history across all dates" in c for c in captions)
    assert not any("selected date period limits" in c for c in captions)


def test_average_monthly_spend_includes_confirmed_zero_month_and_excludes_gaps():
    rows = [
        # June 2026: complete zero-transaction covered month (must count as 0.0 in denominator).
        # July 2026: uncovered month (must be excluded).
        (date(2026, 8, 10), "Aug expense", -45567, "Rent"),
        (date(2026, 9, 10), "Sep expense", -47489, "Rent"),
        (date(2026, 10, 10), "Oct expense", -66730, "Rent"),
        (date(2026, 11, 10), "Nov expense", -45550, "Rent"),
        # December 2026: partial month (must be excluded from average).
        (date(2026, 12, 5), "Partial Dec expense", -99999, "Shopping"),
    ]
    coverage_intervals = [
        (date(2026, 6, 1), date(2026, 6, 30)),
        (date(2026, 8, 1), date(2026, 11, 30)),
        (date(2026, 12, 1), date(2026, 12, 15)),
    ]

    overview = main.build_dashboard_overview(
        rows,
        "all",
        coverage_intervals=coverage_intervals,
        account_currency="INR",
    )
    assert (
        "Average monthly spend (5 complete covered months, incl. confirmed zero-transaction months): 41,067 INR"
        in overview["insights"]["insights"]
    )
    # Forecast behavior remains unchanged (uses trailing 3 complete months Aug-Nov -> 53,256.33).
    assert overview["forecast"]["available"] is True
    assert overview["forecast"]["forecast_amount"] == 53256.33

    # Uncovered-only / partial-only history withholds the average.
    incomplete_overview = main.build_dashboard_overview(
        [(date(2026, 7, 10), "Uncovered July", -500, "Food"), (date(2026, 12, 5), "Partial Dec", -300, "Food")],
        "all",
        coverage_intervals=[(date(2026, 12, 1), date(2026, 12, 15))],
        account_currency="INR",
    )
    assert (
        "Statement coverage is incomplete; confirm statement periods before relying on monthly averages."
        in incomplete_overview["insights"]["insights"]
    )

    # Single complete covered month uses singular label and includes only complete months.
    single_overview = main.build_dashboard_overview(
        [(date(2026, 8, 10), "Aug only", -1200, "Food")],
        "all",
        coverage_intervals=[(date(2026, 8, 1), date(2026, 8, 31))],
        account_currency="INR",
    )
    assert (
        "Average monthly spend (1 complete covered month, incl. confirmed zero-transaction months): 1,200 INR"
        in single_overview["insights"]["insights"]
    )


def test_category_donut_chart_uses_inside_percent_and_spaced_legend():
    import contextlib
    from html import escape as html_escape
    import pandas as pd
    import plotly.express as px

    captured = []
    rendered_html = []

    class _FakeSt:
        def columns(self, _widths):
            return (contextlib.nullcontext(), contextlib.nullcontext())

        def info(self, _msg):
            raise AssertionError("unexpected info")

        def plotly_chart(self, fig, **_kwargs):
            captured.append(fig)

        def markdown(self, body, **_kwargs):
            rendered_html.append(body)

    source = DASHBOARD.read_text(encoding="utf-8")
    start = source.index("def show_category_chart(")
    end = source.index("\ndef show_coverage_summary(")
    namespace = {
        "pd": pd,
        "px": px,
        "st": _FakeSt(),
        "html_escape": html_escape,
        "amount_axis_label": "Amount (INR)",
        "currency_unit": "INR",
    }
    exec(source[start:end], namespace)
    rows = [{"category": f"Cat {i}", "total": float(1000 - i * 60)} for i in range(14)]
    rows[0]["category"] = "<script>Cat 0</script>"
    namespace["show_category_chart"](rows)

    assert len(captured) == 2
    donut = captured[1]
    trace = donut.data[0]
    assert trace.hole == 0.58
    assert trace.textposition == "inside"
    assert trace.textinfo == "percent"
    assert trace.insidetextorientation == "horizontal"
    assert donut.layout.height == 330
    assert donut.layout.showlegend is False
    assert donut.layout.uniformtext.minsize == 10
    assert donut.layout.uniformtext.mode == "hide"
    assert len(rendered_html) == 1
    assert "flex-wrap:wrap" in rendered_html[0]
    assert "&lt;script&gt;Cat 0&lt;/script&gt;" in rendered_html[0]
    assert "Cat 13" in rendered_html[0]


def test_settings_delete_alerts_use_scoped_high_contrast_css():
    source = DASHBOARD.read_text(encoding="utf-8")
    assert 'with st.container(key="settings_delete_controls"):' in source
    assert '.st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"])' in source
    assert '.st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentError"])' in source
    assert "#78350F" in source and "#FEF3C7" in source
    assert "#7F1D1D" in source and "#FEE2E2" in source


def _load_csv_sanitizers():
    from csv_export import neutralize_spreadsheet_formula, safe_csv_bytes

    def sanitize_frame(frame):
        import pandas as pd

        export = frame.loc[:, ["date", "description", "amount", "category"]].copy()
        export["amount"] = pd.to_numeric(export["amount"], errors="coerce")
        for col in ("date", "description", "category"):
            export[col] = export[col].map(
                lambda value: "" if value is None or (isinstance(value, float) and pd.isna(value)) else neutralize_spreadsheet_formula(value)
            )
        assert isinstance(safe_csv_bytes(export), bytes)
        return export

    return (
        lambda value: "" if value is None or (isinstance(value, float) and value != value) else neutralize_spreadsheet_formula(value),
        sanitize_frame,
    )


def test_csv_formula_sanitization_escapes_text_triggers_and_preserves_numbers():
    import pandas as pd

    escape_cell, sanitize_frame = _load_csv_sanitizers()
    assert escape_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert escape_cell("+1+1") == "'+1+1"
    assert escape_cell("-2+3") == "'-2+3"
    assert escape_cell("@cmd|' /C calc'!A0") == "'@cmd|' /C calc'!A0"
    assert escape_cell("\t=1") == "'\t=1"
    assert escape_cell("\r=1") == "'\r=1"
    assert escape_cell("\n=1") == "'\n=1"
    assert escape_cell("  =SUM(A1)") == "'  =SUM(A1)"
    assert escape_cell("\t+1+1") == "'\t+1+1"
    assert escape_cell(" -2+3") == "' -2+3"
    assert escape_cell("   @foo") == "'   @foo"
    assert escape_cell("\n=1") == "'\n=1"
    assert escape_cell("Coffee-Shop") == "Coffee-Shop"
    assert escape_cell("2026-01-02") == "2026-01-02"
    assert escape_cell("") == ""
    assert escape_cell(None) == ""
    assert escape_cell(float("nan")) == ""
    assert escape_cell(-12.5) == -12.5
    assert escape_cell(250) == 250
    assert escape_cell(True) is True

    original = pd.DataFrame(
        [
            {
                "id": 99,
                "date": "=2026-01-01",
                "description": "  +HYPERLINK(\"https://example.invalid\")",
                "amount": -12.5,
                "category": "@Food",
                "needs_categorization": True,
                "categorization_explanation": {"explanation_method": "fallback"},
            },
            {
                "id": 100,
                "date": "2026-01-02",
                "description": "Normal-Cafe",
                "amount": 500.0,
                "category": "Income",
                "needs_categorization": False,
                "categorization_explanation": {"explanation_method": "keyword_rule"},
            },
            {
                "id": 101,
                "date": None,
                "description": "-10+20",
                "amount": "not-a-number",
                "category": "\tUtilities",
                "needs_categorization": False,
                "categorization_explanation": None,
            },
        ]
    )
    sanitized = sanitize_frame(original)
    assert list(sanitized.columns) == ["date", "description", "amount", "category"]
    assert original.loc[0, "description"] == "  +HYPERLINK(\"https://example.invalid\")"
    assert sanitized.loc[0, "date"] == "'=2026-01-01"
    assert sanitized.loc[0, "description"] == "'  +HYPERLINK(\"https://example.invalid\")"
    assert sanitized.loc[0, "category"] == "'@Food"
    assert sanitized.loc[0, "amount"] == -12.5
    assert sanitized.loc[1, "date"] == "2026-01-02"
    assert sanitized.loc[1, "description"] == "Normal-Cafe"
    assert sanitized.loc[1, "amount"] == 500.0
    assert sanitized.loc[2, "date"] == ""
    assert sanitized.loc[2, "description"] == "'-10+20"
    assert sanitized.loc[2, "category"] == "'\tUtilities"
    assert pd.isna(sanitized.loc[2, "amount"])


def test_transactions_both_csv_exports_escape_formulas_and_leave_table_unchanged(monkeypatch):
    import csv
    from io import StringIO
    import streamlit as st

    downloads = {}
    original_download_button = st.download_button

    def capture_download_button(label, data, file_name=None, mime=None, *args, **kwargs):
        downloads[label] = data
        return original_download_button(label, data, file_name=file_name, mime=mime, *args, **kwargs)

    monkeypatch.setattr(st, "download_button", capture_download_button)
    overview = _base_overview(needs_count=0)
    rows = [
        {
            "id": 10,
            "date": "2026-01-02",
            "description": "=SUM(1,2)",
            "amount": -12.5,
            "category": "@Food",
            "needs_categorization": False,
            "categorization_explanation": {"explanation_method": "keyword_rule", "explanation": "rule"},
        },
        {
            "id": 11,
            "date": "2026-01-03",
            "description": "  +1+1",
            "amount": 500.0,
            "category": "-Income",
            "needs_categorization": False,
            "categorization_explanation": {"explanation_method": "fallback", "explanation": "fb"},
        },
    ]

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "CSV User", "email": "c@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/dashboard-overview"):
            return SimpleNamespace(status_code=200, json=lambda: overview, text="")
        return SimpleNamespace(status_code=200, json=lambda: rows, headers={"X-Has-More": "false"}, text="")

    app = _authenticated_app(monkeypatch, fake_get, name="CSV User")
    app.radio(key="workspace_page").set_value("Transactions")
    app.run(timeout=20)

    # Display DataFrame remains untouched (not quote-prefixed).
    displayed = app.dataframe[0].value
    assert list(displayed.columns) == ["Date", "Description", "Amount (imported units)", "Category"]
    assert list(displayed["Description"]) == ["=SUM(1,2)", "  +1+1"]
    assert list(displayed["Category"]) == ["@Food", "-Income"]

    app.button(key="prepare_all_export").click().run(timeout=20)
    for label in ("Export current page as CSV", "Download all filtered transactions"):
        csv_text = downloads[label].decode("utf-8")
        parsed = list(csv.reader(StringIO(csv_text)))
        assert parsed == [
            ["date", "description", "amount", "category"],
            ["2026-01-02", "'=SUM(1,2)", "-12.5", "'@Food"],
            ["2026-01-03", "'  +1+1", "500.0", "'-Income"],
        ]
        assert "categorization_explanation" not in csv_text
        assert "needs_categorization" not in csv_text


def test_settings_delete_account_requires_password_and_handles_errors(monkeypatch):
    delete_calls = []
    overview = _base_overview(needs_count=0)

    def fake_get(url, **_kwargs):
        if url.endswith("/me"):
            return SimpleNamespace(status_code=200, json=lambda: {"id": 73, "name": "Delete User", "email": "d@example.com", "role": "user", "is_active": True}, text="")
        if url.endswith("/merchant-rules"):
            return SimpleNamespace(status_code=200, json=lambda: [], text="")
        return SimpleNamespace(status_code=200, json=lambda: overview, text="")

    def fake_delete_error(status_code, detail):
        def _handler(url, **kwargs):
            delete_calls.append((url, kwargs))
            return SimpleNamespace(status_code=status_code, json=lambda: {"detail": detail}, text="")
        return _handler

    app = _authenticated_app(monkeypatch, fake_get, name="Delete User")
    app.radio(key="workspace_page").set_value("Settings")
    app.run(timeout=20)

    assert app.button(key="del_acct").disabled is True
    app.checkbox(key="confirm_acct").set_value(True)
    app.run(timeout=20)
    assert app.button(key="del_acct").disabled is False

    # Blank / whitespace password blocked without sending HTTP DELETE.
    monkeypatch.setattr(requests, "delete", fake_delete_error(200, "should not run"))
    app.text_input(key="delete_account_password").set_value("   ")
    app.run(timeout=20)
    app.button(key="del_acct").click().run(timeout=20)
    assert delete_calls == []
    assert any("Enter your current password" in e.value for e in app.error)
    assert app.session_state["logged_in"] is True

    # 403 wrong password keeps session logged in and surfaces error.
    monkeypatch.setattr(requests, "delete", fake_delete_error(403, "Incorrect password"))
    app.text_input(key="delete_account_password").set_value("wrong-pw")
    app.run(timeout=20)
    app.button(key="del_acct").click().run(timeout=20)
    assert len(delete_calls) == 1
    assert delete_calls[-1][0].endswith("/delete-account")
    assert delete_calls[-1][1]["headers"] == {"Authorization": "Bearer synthetic-token"}
    assert delete_calls[-1][1]["json"] == {"password": "wrong-pw"}
    assert app.session_state["logged_in"] is True
    assert any("Incorrect password" in e.value for e in app.error)

    # 429 and 503 also keep the session intact.
    monkeypatch.setattr(requests, "delete", fake_delete_error(429, "Too many failed password attempts."))
    app.button(key="del_acct").click().run(timeout=20)
    assert app.session_state["logged_in"] is True
    assert any("Too many failed password attempts" in e.value for e in app.error)

    monkeypatch.setattr(requests, "delete", fake_delete_error(503, "Account service temporarily unavailable."))
    app.button(key="del_acct").click().run(timeout=20)
    assert app.session_state["logged_in"] is True
    assert any("temporarily unavailable" in e.value for e in app.error)

    # 200 resets session and clears delete_account_password and confirm_acct.
    monkeypatch.setattr(requests, "delete", fake_delete_error(200, "Account deleted successfully"))
    app.text_input(key="delete_account_password").set_value("correct-pw")
    app.run(timeout=20)
    app.button(key="del_acct").click().run(timeout=20)
    assert delete_calls[-1][1]["json"] == {"password": "correct-pw"}
    assert app.session_state["logged_in"] is False
    assert "delete_account_password" not in app.session_state
    assert "confirm_acct" not in app.session_state


def test_login_handles_rate_limit_429_and_service_unavailable_503(monkeypatch):
    monkeypatch.setattr(
        requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "120"},
            json=lambda: {"detail": "Too many failed sign-in attempts."},
            text="",
        ),
    )
    app_429 = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app_429.text_input(key="login_email").set_value("user@example.com")
    app_429.text_input(key="login_password").set_value("wrong-pw")
    app_429.button(key="login_btn").click().run(timeout=20)
    assert not app_429.exception
    assert app_429.session_state["logged_in"] is False
    assert any("120 seconds" in e.value for e in app_429.error)

    monkeypatch.setattr(
        requests,
        "post",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=503,
            headers={},
            json=lambda: {"detail": "Sign-in is temporarily unavailable."},
            text="",
        ),
    )
    app_503 = AppTest.from_file(str(DASHBOARD)).run(timeout=20)
    app_503.text_input(key="login_email").set_value("user@example.com")
    app_503.text_input(key="login_password").set_value("wrong-pw")
    app_503.button(key="login_btn").click().run(timeout=20)
    assert not app_503.exception
    assert app_503.session_state["logged_in"] is False
    assert any("temporarily unavailable" in e.value for e in app_503.error)
