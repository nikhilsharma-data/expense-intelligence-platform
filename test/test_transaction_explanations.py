from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
from fastapi.testclient import TestClient

import main
from transaction_explanations import (
    build_transaction_categorization_explanation,
    format_categorization_explanation,
)


def test_categorize_keeps_existing_category_assignment_and_explains_winning_rule():
    description = "FOOD AMAZON MART"

    assert main.categorize(description) == "Food"
    explanation = build_transaction_categorization_explanation(
        description, "Food", main.categorize, categorization_source="keyword_rule"
    )

    assert explanation["assigned_category"] == "Food"
    assert explanation["explanation_method"] == "keyword_rule"
    assert explanation["matched_keyword"] == "FOOD"
    assert explanation["matched_rule"] == "Food category rule"
    assert explanation["current_rule_category"] == "Food"


def test_merchant_rule_and_manual_explanations_never_use_ml_terms():
    merchant_exp = build_transaction_categorization_explanation(
        "UPI NETFLIX REF 123456",
        "Food",
        main.categorize,
        categorization_source="merchant_rule",
        merchant_rule_name="Netflix",
    )
    assert merchant_exp["explanation_method"] == "merchant_rule"
    assert "Netflix" in merchant_exp["explanation"]
    assert merchant_exp["matched_keyword"] is None
    assert format_categorization_explanation(merchant_exp)["method_label"] == "Merchant rule"

    manual_exp = build_transaction_categorization_explanation(
        "AMAZON PURCHASE",
        "Food",
        main.categorize,
        categorization_source="manual",
    )
    assert manual_exp["explanation_method"] == "manual"
    assert "manually" in manual_exp["explanation"].lower()
    assert format_categorization_explanation(manual_exp)["method_label"] == "Manual assignment"
    combined = (merchant_exp["explanation"] + manual_exp["explanation"]).lower()
    assert not any(term in combined for term in ("lime", "naive bayes", "logistic regression", "surrogate"))


def test_null_provenance_does_not_invent_explanation():
    explanation = build_transaction_categorization_explanation(
        "FOOD AMAZON MART", "Food", main.categorize, categorization_source=None
    )

    assert explanation["explanation_method"] == "unavailable"
    assert explanation["matched_keyword"] is None
    assert "provenance" in explanation["explanation"].lower()


def test_others_fallback_explains_that_no_configured_rule_matched():
    explanation = build_transaction_categorization_explanation(
        "XYZ RANDOM MERCHANT", "Others", main.categorize, categorization_source="fallback"
    )

    assert main.categorize("XYZ RANDOM MERCHANT") == "Others"
    assert explanation["explanation_method"] == "fallback"
    assert explanation["matched_keyword"] is None
    assert explanation["matched_rule"] is None
    assert "review" in explanation["explanation"].lower()
    assert "No configured keyword rule or saved merchant rule matched" in explanation["explanation"]


def test_historical_category_mismatch_does_not_claim_a_current_rule_match():
    explanation = build_transaction_categorization_explanation(
        "AMAZON PURCHASE", "Food", main.categorize, categorization_source="keyword_rule"
    )

    assert explanation["assigned_category"] == "Food"
    assert explanation["explanation_method"] == "unavailable"
    assert explanation["matched_keyword"] is None
    assert explanation["current_rule_category"] == "Shopping"
    assert "historical rule rationale cannot be verified" in explanation["explanation"]


def test_unavailable_explanation_when_categorizer_cannot_identify_keyword():
    explanation = build_transaction_categorization_explanation(
        "SAMPLE",
        "Food",
        lambda _desc, explain=False: {"category": "Food", "matched_keyword": None},
        categorization_source="keyword_rule",
    )

    assert explanation["explanation_method"] == "unavailable"
    assert explanation["matched_keyword"] is None
    assert "could not be identified" in explanation["explanation"]

    formatted = format_categorization_explanation(None)
    assert formatted["method_label"] == "Historical rationale unavailable"
    assert "unavailable" in formatted["message"].lower()


def test_authenticated_transactions_api_adds_explanation_and_stays_user_scoped(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    conn = MagicMock()
    auth_cursor = MagicMock()
    auth_cursor.fetchone.return_value = (4, "user", True, "Test User", "person@example.com")
    conn.cursor.return_value.__enter__.return_value = auth_cursor
    handler_cursor = conn.cursor.return_value
    handler_cursor.fetchall.side_effect = [
        [
            (1, datetime(2026, 1, 5).date(), "FOOD AMAZON MART", -12.5, "Food", False, "keyword_rule", "food amazon mart"),
            (2, datetime(2026, 1, 4).date(), "XYZ RANDOM MERCHANT", -7.0, "Others", True, "fallback", "xyz random merchant"),
            (3, datetime(2026, 1, 3).date(), "UPI NETFLIX REF 123456", -15.0, "Food", False, "merchant_rule", "netflix"),
            (4, datetime(2026, 1, 2).date(), "LEGACY ROW", -20.0, "Food", False, None, None),
        ],
        [("netflix", "Netflix")],
    ]
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    token = jwt.encode(
        {
            "sub": "73",
            "token_version": 4,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        main.JWT_SECRET_KEY,
        algorithm=main.JWT_ALGORITHM,
    )

    response = TestClient(main.app).get(
        "/transactions", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    sql, params = handler_cursor.execute.call_args_list[0].args
    assert "WHERE user_id = %s" in sql
    assert params == (73,)
    rule_sql, rule_params = handler_cursor.execute.call_args_list[1].args
    assert "user_merchant_rules" in rule_sql
    assert rule_params == (73,)
    rows = response.json()
    assert rows[0]["id"] == 1
    assert rows[0]["needs_categorization"] is False
    assert rows[0]["categorization_explanation"]["matched_keyword"] == "FOOD"
    assert rows[0]["categorization_explanation"]["explanation_method"] == "keyword_rule"
    assert rows[1]["needs_categorization"] is True
    assert rows[1]["categorization_explanation"]["explanation_method"] == "fallback"
    assert rows[2]["categorization_explanation"]["explanation_method"] == "merchant_rule"
    assert "Netflix" in rows[2]["categorization_explanation"]["explanation"]
    assert rows[3]["categorization_explanation"]["explanation_method"] == "unavailable"


def test_transactions_api_rejects_unauthenticated_access_to_explanations(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    factory = MagicMock(side_effect=AssertionError("DB must not be accessed"))
    monkeypatch.setattr(main, "get_db_connection", factory)

    response = TestClient(main.app).get("/transactions")

    assert response.status_code == 401
    factory.assert_not_called()
