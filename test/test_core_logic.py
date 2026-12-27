import pytest

from main import (
    SUPPORTED_CATEGORIES,
    safe_number,
    parse_money,
    categorize,
    categorize_for_user,
    normalize_merchant,
    safe_display_merchant,
    get_date_filter,
    build_date_clause,
    parse_dr_cr_text_line,
    parse_pdf_text_transactions,
    extract_pdf_transactions,
)
from fastapi import HTTPException


# ---------------------------------------------------
# safe_number
# ---------------------------------------------------

def test_safe_number_with_value():
    assert safe_number(100) == 100.0


def test_safe_number_with_none():
    assert safe_number(None) == 0.0


# ---------------------------------------------------
# parse_money
# ---------------------------------------------------

def test_parse_money_with_commas():
    assert parse_money("1,250.50") == 1250.50


def test_parse_money_with_rupee_symbol():
    assert parse_money("₹2,500") == 2500.0


def test_parse_money_with_inr():
    assert parse_money("INR 10,000") == 10000.0


def test_parse_money_empty_value():
    assert parse_money("") is None


def test_parse_money_invalid_value():
    assert parse_money("ABC") is None


@pytest.mark.parametrize("value", ["NaN", "inf", "-inf"])
def test_parse_money_rejects_non_finite_values(value):
    assert parse_money(value) is None


def test_malformed_pdf_returns_safe_validation_error(monkeypatch):
    import main

    def fail_to_open(_source):
        raise ValueError("parser detail")

    monkeypatch.setattr(main.pdfplumber, "open", fail_to_open)
    with pytest.raises(HTTPException) as error:
        extract_pdf_transactions(b"not a PDF")
    assert error.value.status_code == 422
    assert "parser detail" not in error.value.detail


# ---------------------------------------------------
# categorize
# ---------------------------------------------------

@pytest.mark.parametrize(
    "description, expected_category",
    [
        ("SWIGGY FOOD ORDER", "Food"),
        ("ZOMATO ONLINE", "Food"),
        ("UBER TRIP", "Transport"),
        ("DMART PURCHASE", "Groceries"),
        ("NETFLIX SUBSCRIPTION", "Subscriptions"),
        ("AMAZON PURCHASE", "Shopping"),
        ("SALARY CREDIT", "Income"),
        ("ATM CASH WITHDRAWAL", "Cash Withdrawal"),
        ("MUTUAL FUND SIP", "Investments"),
        ("ELECTRICITY BILL", "Utilities"),
    ],
)
def test_categorize(description, expected_category):
    assert categorize(description) == expected_category


def test_categorize_unknown_transaction():
    assert categorize("XYZ RANDOM MERCHANT 123") == "Others"


def test_supported_categories_matches_all_19_categories():
    assert len(SUPPORTED_CATEGORIES) == 19
    assert len(set(SUPPORTED_CATEGORIES)) == 19
    assert "Others" in SUPPORTED_CATEGORIES
    assert "EMI & Loans" in SUPPORTED_CATEGORIES


@pytest.mark.parametrize(
    ("description", "expected_key"),
    [
        ("UPI NETFLIX REF 123456", "netflix"),
        ("UPI/SWIGGY/123456789012/alice@okaxis", "swiggy"),
        ("NEFT-SBIN0001234-ACME CORP INV 556677", "acme corp"),
        ("Freshmart Grocery Store", "freshmart grocery store"),
        ("RS Enterprises", "rs enterprises"),
        ("RS Traders", "rs traders"),
        ("RS Bakery", "rs bakery"),
        ("RS-Enterprises REF 998877", "rs enterprises"),
        ("RS. Enterprises", "rs enterprises"),
        ("RS 500 CAFE", "cafe"),
        ("RS. 1,250.50 SWIGGY", "swiggy"),
        ("RS500 CAFE", "cafe"),
        ("SWIGGY RS 250", "swiggy"),
        ("UPI/RS 500/SWIGGY/123456", "swiggy"),
        ("TEA SHOP", "tea shop"),
        ("TEA STORE", "tea store"),
        ("RS 500", None),
        ("RS 500/-", None),
        ("RS 500 STORE", None),
        ("RS-123456", None),
        ("RS STORE", None),
        ("RS SHOP", None),
        ("RS PAYMENT", None),
        ("RS BANK", None),
        ("Payment RS", None),
        ("RS", None),
        ("STORE-123456", None),
        ("SHOP 445511", None),
        ("ONLINE SHOPPING STORE", None),
        ("ATM CASH WITHDRAWAL", None),
        ("UPI PAYTM 9876543210", None),
        ("PAYMENT TO BANK", None),
        ("   ", None),
    ],
)
def test_normalize_merchant_edge_cases_and_generic_rejections(description, expected_key):
    assert normalize_merchant(description) == expected_key


def test_normalize_merchant_avoids_unrelated_collisions_and_strips_personal_refs():
    assert normalize_merchant("TEA SHOP") != normalize_merchant("TEA STORE")
    assert normalize_merchant("ACME RETAIL") != normalize_merchant("ZENITH RETAIL")
    display = safe_display_merchant("UPI/SWIGGY/123456789012/alice@okaxis/REF987654")
    assert display == "Swiggy"
    assert "alice" not in display.lower()
    assert "123456789012" not in display
    assert "okaxis" not in display.lower()
    assert safe_display_merchant("STORE-123456") is None
    assert safe_display_merchant("RS Enterprises") == "RS Enterprises"
    assert normalize_merchant("RS Enterprises") != normalize_merchant("RS Traders")
    assert normalize_merchant("RS Enterprises") != normalize_merchant("RS Bakery")
    assert normalize_merchant("RS Enterprises") != normalize_merchant("ABC Enterprises")


def test_categorize_for_user_priority_and_needs_categorization():
    # User merchant rule overrides unchanged keyword rules.
    assert categorize_for_user("UPI NETFLIX REF 123456", {"netflix": "Food"}) == (
        "Food", False, "netflix", "merchant_rule"
    )
    # Without a user rule, existing keyword rules apply.
    assert categorize_for_user("UPI NETFLIX REF 123456", {}) == (
        "Subscriptions", False, "netflix", "keyword_rule"
    )
    # Unmatched descriptions fall back to Others and set needs_categorization = True.
    assert categorize_for_user("XYZ RANDOM MERCHANT", {}) == (
        "Others", True, "xyz random merchant", "fallback"
    )
    # Generic descriptions produce normalized_merchant=None without changing keyword priority.
    assert categorize_for_user("STORE-123456", {}) == (
        "Shopping", False, None, "keyword_rule"
    )
    # Generic descriptions with no matching keyword still fall back cleanly.
    assert categorize_for_user("PAYMENT TO BANK", {}) == (
        "Others", True, None, "fallback"
    )
    # Explicit user rule mapping to Others clears needs_categorization.
    assert categorize_for_user("UPI NETFLIX REF 123456", {"netflix": "Others"}) == (
        "Others", False, "netflix", "merchant_rule"
    )


# ---------------------------------------------------
# get_date_filter
# ---------------------------------------------------

def test_get_date_filter_all():
    assert get_date_filter("all") is None


def test_get_date_filter_30_days():
    result = get_date_filter("30d")
    assert result is not None


def test_get_date_filter_90_days():
    result = get_date_filter("90d")
    assert result is not None


def test_get_date_filter_ytd():
    result = get_date_filter("ytd")
    assert result is not None


# ---------------------------------------------------
# build_date_clause
# ---------------------------------------------------

def test_build_date_clause_without_date():
    clause, params = build_date_clause(None)

    assert clause == ""
    assert params == ()


def test_build_date_clause_with_date():
    test_date = get_date_filter("30d")

    clause, params = build_date_clause(test_date)

    assert clause == " AND date >= %s"
    assert params == (test_date,)


# ---------------------------------------------------
# PDF line parsing
# ---------------------------------------------------

def test_parse_dr_cr_text_line_debit():
    line = "01/01/2026 SWIGGY FOOD 450.00(Dr) 10,000.00(Dr)"

    result = parse_dr_cr_text_line(line)

    assert result is not None

    date_value, description, amount = result

    assert date_value == "01/01/2026"
    assert "SWIGGY" in description
    assert amount == -450.00


def test_parse_dr_cr_text_line_credit():
    line = "02/01/2026 SALARY CREDIT 60000.00(Cr) 70000.00(Cr)"

    result = parse_dr_cr_text_line(line)

    assert result is not None

    date_value, description, amount = result

    assert date_value == "02/01/2026"
    assert "SALARY" in description
    assert amount == 60000.00


def test_parse_dr_cr_text_line_invalid():
    line = "This is not a transaction"

    assert parse_dr_cr_text_line(line) is None


# ---------------------------------------------------
# PDF text transaction parsing
# ---------------------------------------------------

def test_parse_pdf_text_transactions():
    text = """
    01/01/2026 SWIGGY FOOD 450.00(Dr) 10,000.00(Dr)
    02/01/2026 SALARY CREDIT 60000.00(Cr) 70000.00(Cr)
    """

    transactions = parse_pdf_text_transactions(text)

    assert len(transactions) == 2

    assert transactions[0][2] == -450.00
    assert transactions[1][2] == 60000.00


def test_extract_pdf_retains_repeated_identical_transaction_rows(monkeypatch):
    import main

    line = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"

    class FakePage:
        def extract_text(self):
            return f"{line}\n{line}"

        def extract_tables(self):
            return []

    class FakePdf:
        pages = [FakePage()]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: FakePdf())

    _text, transactions = extract_pdf_transactions(b"synthetic pdf bytes")

    assert transactions == [
        {"date": "01/01/2026", "description": "COFFEE SHOP", "amount": -5.0},
        {"date": "01/01/2026", "description": "COFFEE SHOP", "amount": -5.0},
    ]
