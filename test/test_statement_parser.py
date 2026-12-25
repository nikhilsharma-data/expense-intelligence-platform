"""Unit and upload-handler checks for supported statement table formats."""

import asyncio
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi import HTTPException, UploadFile

import main
import statement_parser
from statement_parser import (
    StatementParseError,
    StatementParseResult,
    parse_statement_file,
)


def _upload(filename, content):
    return UploadFile(filename=filename, file=BytesIO(content))


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        (
            "statement.csv",
            b"Transaction Date,Narration,Amount\n01-05-2026,Cafe,-25.50\n",
        ),
        (
            "statement.tsv",
            b"Transaction Date\tNarration\tAmount\n01-05-2026\tCafe\t-25.50\n",
        ),
    ],
)
def test_parser_reads_csv_and_tsv_aliases(filename, content):
    result = parse_statement_file(filename, content)

    assert result.transactions == [
        {
            "row_number": 2,
            "date": date(2026, 5, 1),
            "description": "Cafe",
            "amount": -25.5,
            "source_transaction_id": None,
        }
    ]
    assert result.rows_seen == 1
    assert result.rows_skipped == 0


def test_parser_reads_real_xlsx_with_openpyxl():
    workbook = BytesIO()
    pd.DataFrame([{"Date": "2026-05-01", "Description": "Synthetic shop", "Amount": "25.00"}]).to_excel(
        workbook, index=False, engine="openpyxl"
    )

    result = parse_statement_file("statement.xlsx", workbook.getvalue())

    assert result.transactions[0]["row_number"] == 2
    assert result.transactions[0]["date"] == date(2026, 5, 1)
    assert result.transactions[0]["description"] == "Synthetic shop"
    assert result.transactions[0]["amount"] == 25.0


def test_parser_reads_real_xls_with_xlrd():
    fixture = Path(__file__).with_name("statement_parser_legacy_sample.xls")

    result = parse_statement_file("statement.xls", fixture.read_bytes())

    assert result.transactions[0]["date"] == date(2026, 5, 1)
    assert result.transactions[0]["description"] == "Legacy XLS cafe"
    assert result.transactions[0]["amount"] == -12.5


def test_parser_dispatches_xls_to_xlrd_reader(monkeypatch):
    calls = []

    def fake_read_excel(source, **kwargs):
        calls.append((source, kwargs))
        return pd.DataFrame(
            [{"Date": "2026-05-01", "Description": "Synthetic shop", "Amount": "25.00"}]
        )

    monkeypatch.setattr(statement_parser.pd, "read_excel", fake_read_excel)
    result = parse_statement_file("statement.xls", b"synthetic workbook")

    assert result.transactions[0]["amount"] == 25.0
    assert result.transactions[0]["row_number"] == 2
    assert len(calls) == 1
    assert isinstance(calls[0][0], BytesIO)
    assert calls[0][1] == {"dtype": str, "keep_default_na": False}


@pytest.mark.parametrize("extension", ["html", "htm"])
def test_parser_reads_real_html_table_with_lxml(extension):
    content = b"""<html><body><table>
    <tr><th>Txn Date</th><th>Narration</th><th>Amount</th><th>Dr/Cr</th></tr>
    <tr><td>01/05/2026</td><td>Test cafe</td><td>12.50</td><td>DR</td></tr>
    </table></body></html>"""

    result = parse_statement_file(f"statement.{extension}", content)

    assert result.transactions[0]["date"] == date(2026, 5, 1)
    assert result.transactions[0]["amount"] == -12.5


@pytest.mark.parametrize("extension", ["xls", "xlsx"])
def test_parser_dispatches_excel_formats_to_excel_reader(monkeypatch, extension):
    calls = []

    def fake_read_excel(source, **kwargs):
        calls.append((source, kwargs))
        return pd.DataFrame([{"Date": "2026-05-01", "Description": "Synthetic shop", "Amount": "25.00"}])

    monkeypatch.setattr(statement_parser.pd, "read_excel", fake_read_excel)
    result = parse_statement_file(f"statement.{extension}", b"synthetic workbook")

    assert result.transactions[0]["amount"] == 25.0
    assert calls[0][1] == {"dtype": str, "keep_default_na": False}


@pytest.mark.parametrize("extension", ["html", "htm"])
def test_parser_dispatches_html_formats_to_table_reader(monkeypatch, extension):
    calls = []

    def fake_read_html(source):
        calls.append(source)
        return [
            pd.DataFrame(
                [{"Txn Date": "01/05/2026", "Narration": "Test cafe", "Amount": "12.50", "Dr/Cr": "DR"}]
            )
        ]

    monkeypatch.setattr(statement_parser.pd, "read_html", fake_read_html)
    result = parse_statement_file(f"statement.{extension}", b"synthetic HTML table")

    assert result.transactions[0]["date"] == date(2026, 5, 1)
    assert result.transactions[0]["amount"] == -12.5
    assert len(calls) == 1
    assert isinstance(calls[0], BytesIO)


@pytest.mark.parametrize(
    "invalid_row",
    [
        b"not-a-date,Cafe,-5.00\n",
        b"2026-05-01,Cafe,not-an-amount\n",
        b"2026-05-01,,-5.00\n",
    ],
    ids=["invalid-date", "invalid-amount", "missing-description"],
)
def test_parser_rejects_mixed_valid_and_invalid_transactions(invalid_row):
    content = b"Date,Description,Amount\n2026-05-01,Cafe,-5.00\n" + invalid_row

    with pytest.raises(StatementParseError, match="invalid date, description, or signed amount"):
        parse_statement_file("statement.csv", content)


def test_parser_rejects_unsupported_file_extension():
    with pytest.raises(StatementParseError, match="Unsupported file type"):
        parse_statement_file("statement.docx", b"not a supported statement")


def test_parser_preserves_repeated_legitimate_transactions():
    content = (
        b"Date,Description,Amount\n"
        b"2026-05-01,Cafe,-5.00\n"
        b"2026-05-01,Cafe,-5.00\n"
    )

    result = parse_statement_file("statement.csv", content)

    assert len(result.transactions) == 2
    assert all(result.transactions[0][field] == result.transactions[1][field] for field in ("date", "description", "amount"))
    assert result.transactions[0]["row_number"] != result.transactions[1]["row_number"]


@pytest.mark.parametrize("extension", ["csv", "xls", "xlsx", "tsv", "html", "htm"])
def test_upload_handler_routes_table_formats_through_parser(monkeypatch, extension):
    content = b"synthetic statement content"
    parsed = StatementParseResult(
        transactions=[
            {
                "row_number": 2,
                "date": date(2026, 5, 1),
                "description": "Cafe",
                "amount": -5.0,
                "source_transaction_id": "not stored by the current schema",
            }
        ],
        source_currency_hint="unknown",
        rows_seen=1,
        rows_skipped=0,
    )
    parser_calls = []
    bulk_calls = []
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []

    def fake_parse(filename, upload_bytes, *, maximum_rows, allow_invalid_rows):
        parser_calls.append((filename, upload_bytes, maximum_rows, allow_invalid_rows))
        return parsed

    monkeypatch.setattr(main, "parse_statement_file", fake_parse)
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda cursor, sql, rows, page_size: bulk_calls.append((cursor, sql, list(rows))),
    )

    result = asyncio.run(
        main.upload_file(
            19,
            _upload(f"statement.{extension}", content),
            (conn, cur),
            mode="replace",
            confirm_replace=True,
            confirm_inr=True,
            coverage_start="2026-05-01",
            coverage_end="2026-05-31",
        )
    )

    assert result["status"] == "success"
    assert result["rows_loaded"] == 1
    assert result["rows_skipped"] == 0
    assert result["coverage_recorded"] is True
    assert parser_calls == [
        (f"statement.{extension}", content, main.MAX_UPLOAD_ROWS, True)
    ]
    assert any(
        "DELETE FROM transactions WHERE user_id = %s" in str(call.args[0]) and call.args[1] == (19,)
        for call in cur.execute.call_args_list
    )
    assert any(
        "INSERT INTO user_statement_coverage" in str(call.args[0])
        and call.args[1] == (19, date(2026, 5, 1), date(2026, 5, 31), "user_confirmed")
        for call in cur.execute.call_args_list
    )
    assert bulk_calls[0][2] == [
        (
            19,
            date(2026, 5, 1),
            "Cafe",
            -5.0,
            "Food",
            "not stored by the current schema",
            "cafe",
            False,
            "keyword_rule",
        )
    ]
    conn.commit.assert_called_once()


def test_upload_handler_rejects_parser_error_before_replacement(monkeypatch):
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []
    bulk_calls = []
    monkeypatch.setattr(
        main,
        "parse_statement_file",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StatementParseError("Transaction rows 3 contain an invalid date, description, or signed amount.")
        ),
    )
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda *_args, **_kwargs: bulk_calls.append(True),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(19, _upload("mixed.csv", b"invalid row"), (conn, cur))
        )

    assert error.value.status_code == 422
    assert "invalid date" in error.value.detail
    cur.execute.assert_not_called()
    assert bulk_calls == []
    conn.commit.assert_not_called()


def test_upload_handler_rejects_unsupported_format_before_database_mutation():
    conn, cur = MagicMock(), MagicMock()
    cur.fetchone.side_effect = [("INR",), (0,)]
    cur.fetchall.return_value = []

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(19, _upload("statement.docx", b"unsupported"), (conn, cur))
        )

    assert error.value.status_code == 400
    assert "CSV, XLS, XLSX, TSV, HTML, HTM, or text-based PDF" in error.value.detail
    cur.execute.assert_not_called()
    conn.commit.assert_not_called()


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("100CR", 100.0),
        ("100DR", -100.0),
        ("100 CR", 100.0),
        ("100 DR", -100.0),
        ("1,234.50cr", 1234.5),
        ("1,234.50dr", -1234.5),
    ],
)
def test_parse_indian_amount_handles_dr_cr_with_or_without_whitespace(raw_value, expected):
    assert statement_parser.parse_indian_amount(raw_value) == expected


def test_parser_rejects_conflicting_debit_credit_markers_without_whitespace():
    debit_conflict = b"Date,Description,Debit,Credit\n2026-05-01,Test,100CR,\n"
    credit_conflict = b"Date,Description,Debit,Credit\n2026-05-01,Test,,100DR\n"

    with pytest.raises(StatementParseError, match="invalid date, description, or signed amount"):
        parse_statement_file("debit_conflict.csv", debit_conflict)
    with pytest.raises(StatementParseError, match="invalid date, description, or signed amount"):
        parse_statement_file("credit_conflict.csv", credit_conflict)


@pytest.mark.parametrize(
    "bad_value",
    [float("nan"), float("inf"), float("-inf"), "NaN", "inf", "-inf", "9" * 400, 10**400, True],
)
def test_parse_indian_amount_rejects_nonfinite_boolean_and_overflow(bad_value):
    assert statement_parser.parse_indian_amount(bad_value) is None


def test_parser_allows_legitimate_amount_1_column_alongside_amount():
    content = b"Date,Description,Amount,Amount_1\n2026-05-01,Cafe,-15.00,99.00\n"

    result = parse_statement_file("extra_col.csv", content)

    assert len(result.transactions) == 1
    assert result.transactions[0]["amount"] == -15.0


@pytest.mark.parametrize(
    "content",
    [
        b"Date,Date,Description,Amount\n2026-05-01,2026-05-02,Cafe,-15.00\n",
        b"Date,date,Description,Amount\n2026-05-01,2026-05-02,Cafe,-15.00\n",
        b"Date,Description,Amount,Amount\n2026-05-01,Cafe,-15.00,20.00\n",
    ],
    ids=["exact-duplicate-date", "case-duplicate-date", "exact-duplicate-amount"],
)
def test_parser_rejects_ambiguous_duplicate_headers(content):
    with pytest.raises(StatementParseError, match="duplicate column names"):
        parse_statement_file("dup_headers.csv", content)


@pytest.mark.parametrize(
    ("filename", "content", "expected_hint"),
    [
        ("rs_merchant.csv", b"Date,Description,Amount\n2026-05-01,RS Enterprises,-100.00\n", "unknown"),
        ("usd_narration.csv", b"Date,Description,Amount\n2026-05-01,Card fee USD equivalent,-100.00\n", "unknown"),
        ("eur_ref.csv", b"Date,Description,Amount,Reference\n2026-05-01,Cafe,-10.00,EUR12345\n", "unknown"),
        ("usd_symbol_narration.csv", b"Date,Description,Amount\n2026-05-01,Shop $ deal,-10.00\n", "unknown"),
        (
            "html_css_dollar.html",
            b"<html><style>.x{content:'$'}</style><body><table><tr><th>Date</th><th>Description</th><th>Amount</th></tr><tr><td>01/05/2026</td><td>RS Mart</td><td>-10.00</td></tr></table></body></html>",
            "unknown",
        ),
        ("inr_header.csv", b"Date,Description,Amount (INR)\n2026-05-01,Cafe,-10.00\n", "INR"),
        ("inr_column.csv", b"Date,Description,Amount,Currency\n2026-05-01,Cafe,-10.00,INR\n", "INR"),
        ("usd_column.csv", b"Date,Description,Amount,Currency\n2026-05-01,Cafe,-10.00,USD\n", "foreign"),
        ("mixed_currency_col.csv", b"Date,Description,Amount,Currency\n2026-05-01,Cafe,-10.00,INR\n2026-05-02,Tea,-5.00,USD\n", "foreign"),
    ],
)
def test_currency_hint_ignores_narration_and_markup_noise(filename, content, expected_hint):
    result = parse_statement_file(filename, content)

    assert result.source_currency_hint == expected_hint


def test_foreign_currency_amount_header_raises_non_inr_error():
    content = b"Date,Description,Amount (USD)\n2026-05-01,Cafe,-10.00\n"

    with pytest.raises(StatementParseError, match="non-INR currency"):
        parse_statement_file("usd_header.csv", content)


def test_pdf_currency_hint_uses_statement_metadata_not_narration():
    assert statement_parser.currency_hint("01-05-2026 RS STORES USD FEE 50.00(Dr) 100.00(Cr)") == "unknown"
    assert statement_parser.currency_hint("Account Currency: INR\n01-05-2026 Cafe 50.00(Dr) 100.00(Cr)") == "INR"
    assert statement_parser.currency_hint("Statement Currency: USD\n01-05-2026 Cafe 50.00(Dr) 100.00(Cr)") == "foreign"
