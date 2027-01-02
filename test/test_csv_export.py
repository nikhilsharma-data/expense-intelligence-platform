import csv
from io import StringIO
import math

import pandas as pd

from csv_export import neutralize_spreadsheet_formula, safe_csv_bytes


def test_neutralizes_formula_prefixes_control_chars_bom_and_leading_whitespace():
    values = [
        "=HYPERLINK(\"https://example.invalid\",\"click\")",
        "+SUM(1,2)",
        "-1+1",
        "@SUM(A1:A2)",
        "\t=1+1",
        "\r=1+1",
        "\n=1+1",
        "\v=1+1",
        "\f=1+1",
        "\ufeff=1+1",
        "\tbenign",
        "\rbenign",
        "\nbenign",
        "\vbenign",
        "\fbenign",
        "\ufeffbenign",
        "  =1+1",
        "   +2+3",
        " -4+5",
        "   @foo",
        " \t\r\n\v\f\ufeff=1+1",
    ]

    for value in values:
        escaped = neutralize_spreadsheet_formula(value)
        assert escaped == "'" + value


def test_preserves_benign_text_and_non_text_values():
    assert neutralize_spreadsheet_formula("Swiggy order 123") == "Swiggy order 123"
    assert neutralize_spreadsheet_formula("Coffee-Shop") == "Coffee-Shop"
    assert neutralize_spreadsheet_formula("2026-01-02") == "2026-01-02"
    assert neutralize_spreadsheet_formula("") == ""
    assert neutralize_spreadsheet_formula(None) is None
    assert math.isnan(neutralize_spreadsheet_formula(float("nan")))
    assert neutralize_spreadsheet_formula(-123.45) == -123.45
    assert neutralize_spreadsheet_formula(250) == 250
    assert neutralize_spreadsheet_formula(0) == 0
    assert neutralize_spreadsheet_formula(True) is True


def test_safe_csv_export_escapes_text_but_preserves_negative_amounts():
    frame = pd.DataFrame(
        {
            "date": ["2027-01-01", None],
            "description": ["  =HYPERLINK(\"https://example.invalid\")", "\tNote"],
            "amount": [-123.45, float("nan")],
            "category": ["@SUM(A1:A2)", "\ufeffUtilities"],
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
        },
        {
            "date": "",
            "description": "'\tNote",
            "amount": "",
            "category": "'\ufeffUtilities",
        },
    ]
    # The caller's DataFrame is not mutated.
    assert frame.loc[0, "description"].startswith("  =")
