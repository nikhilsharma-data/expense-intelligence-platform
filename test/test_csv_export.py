import csv
from io import StringIO

import pandas as pd

from csv_export import neutralize_spreadsheet_formula, safe_csv_bytes


def test_neutralizes_formula_prefixes_and_leading_whitespace():
    values = [
        "=HYPERLINK(\"https://example.invalid\",\"click\")",
        "+SUM(1,2)",
        "-1+1",
        "@SUM(A1:A2)",
        "  =1+1",
        "\t=1+1",
        "\ufeff=1+1",
    ]

    for value in values:
        escaped = neutralize_spreadsheet_formula(value)
        assert escaped == "'" + value


def test_preserves_benign_text_and_non_text_values():
    assert neutralize_spreadsheet_formula("Swiggy order 123") == "Swiggy order 123"
    assert neutralize_spreadsheet_formula("") == ""
    assert neutralize_spreadsheet_formula(None) is None
    assert neutralize_spreadsheet_formula(-123.45) == -123.45
    assert neutralize_spreadsheet_formula(0) == 0


def test_safe_csv_export_escapes_text_but_preserves_negative_amounts():
    frame = pd.DataFrame(
        {
            "date": ["2027-01-01"],
            "description": ["  =HYPERLINK(\"https://example.invalid\")"],
            "amount": [-123.45],
            "category": ["@SUM(A1:A2)"],
        }
    )

    exported = safe_csv_bytes(frame).decode("utf-8")
    rows = list(csv.DictReader(StringIO(exported)))

    assert rows == [
        {
            "date": "2027-01-01",
            "description": "'  =HYPERLINK(\"https://example.invalid\")",
            "amount": "-123.45",
            "category": "'@SUM(A1:A2)",
        }
    ]
    # The caller's DataFrame is not mutated.
    assert frame.loc[0, "description"].startswith("  =")
