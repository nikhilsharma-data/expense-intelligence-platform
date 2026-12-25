"""Focused synthetic tests for safe, text-only PDF ingestion."""

import asyncio
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import HTTPException, UploadFile
import pytest

import main


def _make_pdf(pages):
    """Create a small text-only PDF fixture without a generator dependency."""
    page_ids = [4 + 2 * index for index in range(len(pages))]
    content_ids = [page_id + 1 for page_id in page_ids]
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: ("<< /Type /Pages /Kids [" + " ".join(f"{page_id} 0 R" for page_id in page_ids)
            + f"] /Count {len(pages)} >>").encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for index, lines in enumerate(pages):
        commands = ["BT /F1 11 Tf 40 740 Td"]
        for line in lines:
            escaped = str(line).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({escaped}) Tj 0 -18 Td")
        commands.append("ET")
        stream = "\n".join(commands).encode("ascii")
        page_id = page_ids[index]
        content_id = content_ids[index]
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents "
            + f"{content_id} 0 R >>".encode()
        )
        objects[content_id] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0] * (max(objects) + 1)
    for object_id in sorted(objects):
        offsets[object_id] = len(output)
        output.extend(f"{object_id} 0 obj\n".encode())
        output.extend(objects[object_id] + b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for object_id in range(1, len(offsets)):
        output.extend(f"{offsets[object_id]:010d} 00000 n \n".encode())
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(output)


class _FakePage:
    def __init__(self, text="", tables=None, images=None, error=None):
        self._text = text
        self._tables = tables or []
        self.images = images or []
        self._error = error

    def extract_text(self):
        if self._error:
            raise self._error
        return self._text

    def extract_tables(self):
        return self._tables


class _FakePdf:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _fake_reader(monkeypatch, texts):
    pages = [SimpleNamespace(extract_text=lambda value=text: value) for text in texts]
    monkeypatch.setattr(main, "PdfReader", lambda *_args, **_kwargs: SimpleNamespace(is_encrypted=False, pages=pages))


def _db(account_currency="INR", existing_count=0, existing_rows=(), merchant_rules=()):
    conn, cursor = MagicMock(), MagicMock()
    cursor.fetchone.side_effect = [(account_currency,), (existing_count,)]
    cursor.fetchall.side_effect = [list(existing_rows), list(merchant_rules)]
    return conn, cursor


def _has_sql(cursor, fragment):
    return any(fragment.lower() in str(call.args[0]).lower() for call in cursor.execute.call_args_list)


def test_valid_single_and_multi_page_text_pdfs_extract_all_rows():
    first = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    second = "02/01/2026 BUS PASS 20.00(Dr) 80.00(Dr)"

    _text, one_page = main.extract_pdf_transactions(_make_pdf([[first]]))
    _text, two_pages = main.extract_pdf_transactions(_make_pdf([[first], [second]]))

    assert one_page == [{"date": "01/01/2026", "description": "COFFEE SHOP", "amount": -5.0}]
    assert [row["description"] for row in two_pages] == ["COFFEE SHOP", "BUS PASS"]


def test_empty_and_malformed_pdfs_are_rejected_safely():
    for payload in (b"", b"not a PDF"):
        with pytest.raises(HTTPException) as error:
            main.extract_pdf_transactions(payload)
        assert error.value.status_code == 422


def test_unsupported_selectable_text_page_blocks_the_whole_document():
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    payload = _make_pdf([[transaction], ["Statement summary and account notes"]])

    with pytest.raises(HTTPException, match="page 2"):
        main.extract_pdf_transactions(payload)


def test_page_count_mismatch_rejects_pdf_without_partial_extraction(monkeypatch):
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    _fake_reader(monkeypatch, [transaction, transaction])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: _FakePdf([_FakePage(text=transaction)]))

    with pytest.raises(HTTPException) as error:
        main.extract_pdf_transactions(b"synthetic")

    assert error.value.status_code == 422
    assert "different page counts" in error.value.detail


def test_scanned_or_no_text_page_is_explicitly_unsupported(monkeypatch):
    _fake_reader(monkeypatch, [""])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: _FakePdf([_FakePage(images=[object()])]))

    with pytest.raises(HTTPException, match="Scanned pages without extractable text are unsupported"):
        main.extract_pdf_transactions(b"synthetic")


def test_unreadable_page_is_rejected_even_when_other_pages_have_rows(monkeypatch):
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    _fake_reader(monkeypatch, [transaction, ""])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: _FakePdf([
        _FakePage(text=transaction), _FakePage(error=ValueError("synthetic read failure"))
    ]))

    with pytest.raises(HTTPException, match="page 2"):
        main.extract_pdf_transactions(b"synthetic")


def test_page_limit_is_enforced_at_100(monkeypatch):
    _fake_reader(monkeypatch, [])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: _FakePdf([_FakePage() for _ in range(101)]))

    with pytest.raises(HTTPException) as error:
        main.extract_pdf_transactions(b"synthetic")
    assert error.value.status_code == 413
    assert "100-page limit" in error.value.detail

    _fake_reader(monkeypatch, ["" for _ in range(101)])
    with pytest.raises(HTTPException) as fallback_error:
        main.extract_pdf_transactions(b"synthetic")
    assert fallback_error.value.status_code == 413
    assert "100-page limit" in fallback_error.value.detail


def test_pypdf_text_fallback_recovers_when_pdfplumber_cannot_open(monkeypatch):
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    payload = _make_pdf([[transaction]])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: (_ for _ in ()).throw(ValueError("primary failure")))

    _text, rows = main.extract_pdf_transactions(payload)

    assert len(rows) == 1
    assert rows[0]["description"] == "COFFEE SHOP"


def test_material_extractor_disagreement_rejects_the_pdf(monkeypatch):
    primary_row = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    fallback_row = "02/01/2026 BUS PASS 20.00(Dr) 80.00(Dr)"
    payload = _make_pdf([[fallback_row]])
    monkeypatch.setattr(main.pdfplumber, "open", lambda _source: _FakePdf([_FakePage(text=primary_row)]))

    with pytest.raises(HTTPException, match="extractors disagree"):
        main.extract_pdf_transactions(payload)


def test_identical_legitimate_transactions_are_not_deduplicated():
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"

    _text, rows = main.extract_pdf_transactions(_make_pdf([[transaction, transaction]]))

    assert len(rows) == 2
    assert rows[0] == rows[1]


def test_date_led_unparsed_row_on_a_partly_valid_page_is_rejected():
    valid = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    incomplete = "02/01/2026 BUS PASS amount unavailable"

    with pytest.raises(HTTPException, match="date-led selectable content"):
        main.extract_pdf_transactions(_make_pdf([[valid, incomplete]]))


def test_incomplete_pdf_never_reaches_transaction_deletion():
    transaction = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    conn, cursor = _db(account_currency=None, existing_count=2)
    upload = UploadFile(filename="statement.pdf", file=BytesIO(
        _make_pdf([[transaction], ["Unsupported statement content"]])
    ))

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(
                71,
                upload,
                db=(conn, cursor),
                mode="replace",
                confirm_replace=True,
                confirm_inr=True,
            )
        )

    assert error.value.status_code == 422
    assert "page 2" in error.value.detail
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    cursor.execute.assert_not_called()
    conn.commit.assert_not_called()


def test_invalid_transaction_date_cancels_replacement(monkeypatch):
    monkeypatch.setattr(main, "extract_pdf_transactions", lambda _payload: ("text", [
        {"date": "01/01/2026", "description": "VALID ROW", "amount": -1},
        {"date": "31/02/2026", "description": "INVALID DATE", "amount": -2},
    ]))
    conn, cursor = _db(account_currency="INR", existing_count=1)
    upload = UploadFile(filename="statement.pdf", file=BytesIO(b"synthetic"))

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(
                71,
                upload,
                db=(conn, cursor),
                mode="replace",
                confirm_replace=True,
                confirm_inr=True,
            )
        )

    assert error.value.status_code == 422
    assert "1 transaction row(s) remain invalid" in error.value.detail
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_invalid_extracted_description_rejects_before_mutation(monkeypatch):
    monkeypatch.setattr(main, "extract_pdf_transactions", lambda _payload: ("text", [
        {"date": "01/01/2026", "description": "VALID ROW", "amount": -10.0},
        {"date": "02/01/2026", "description": "   ", "amount": -20.0},
    ]))
    conn, cursor = _db(account_currency="INR", existing_count=1)
    upload = UploadFile(filename="statement.pdf", file=BytesIO(b"synthetic"))

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            main.upload_file(
                72,
                upload,
                db=(conn, cursor),
                mode="replace",
                confirm_replace=True,
                confirm_inr=True,
            )
        )

    assert error.value.status_code == 422
    assert "1 transaction row(s) remain invalid" in error.value.detail
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_valid_pdf_replace_persists_null_currency_and_commits(monkeypatch):
    first = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    second = "02/01/2026 BUS PASS 20.00(Dr) 80.00(Dr)"
    conn, cursor = _db(account_currency=None, existing_count=1)
    inserted = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda _cursor, _sql, rows, page_size: inserted.extend(rows),
    )
    upload = UploadFile(filename="valid.pdf", file=BytesIO(_make_pdf([[first], [second]])))

    result = asyncio.run(
        main.upload_file(
            73,
            upload,
            db=(conn, cursor),
            mode="replace",
            confirm_replace=True,
            confirm_inr=True,
            coverage_start="2026-01-01",
            coverage_end="2026-01-31",
        )
    )

    assert result["status"] == "success"
    assert result["rows_loaded"] == 2
    assert result["account_currency"] == "INR"
    assert result["currency_persisted"] is True
    assert _has_sql(cursor, "DELETE FROM transactions WHERE user_id = %s")
    assert _has_sql(cursor, "UPDATE users SET account_currency = 'INR'")
    assert inserted == [
        (73, date(2026, 1, 1), "COFFEE SHOP", -5.0, "Shopping", None, "coffee shop", False, "keyword_rule"),
        (73, date(2026, 1, 2), "BUS PASS", -20.0, "Transport", None, "bus pass", False, "keyword_rule"),
    ]
    conn.commit.assert_called_once()


def test_valid_pdf_append_preserves_existing_and_duplicate_rows(monkeypatch):
    txn = "01/01/2026 COFFEE SHOP 5.00(Dr) 100.00(Dr)"
    conn, cursor = _db(
        account_currency="INR",
        existing_count=1,
        existing_rows=[(date(2026, 1, 1), "COFFEE SHOP", -5.0)],
    )
    inserted = []
    monkeypatch.setattr(
        main,
        "execute_values",
        lambda _cursor, _sql, rows, page_size: inserted.extend(rows),
    )
    upload = UploadFile(filename="repeat.pdf", file=BytesIO(_make_pdf([[txn, txn]])))

    result = asyncio.run(
        main.upload_file(
            74,
            upload,
            db=(conn, cursor),
            mode="append",
            confirm_inr=False,
            coverage_start="2026-01-01",
            coverage_end="2026-01-31",
        )
    )

    assert result["status"] == "success"
    assert result["rows_loaded"] == 2
    assert len(result["duplicate_candidates"]) == 2
    assert result["account_currency"] == "INR"
    assert result["currency_persisted"] is False
    assert not _has_sql(cursor, "DELETE FROM transactions")
    assert not _has_sql(cursor, "UPDATE users")
    assert inserted == [
        (74, date(2026, 1, 1), "COFFEE SHOP", -5.0, "Shopping", None, "coffee shop", False, "keyword_rule"),
        (74, date(2026, 1, 1), "COFFEE SHOP", -5.0, "Shopping", None, "coffee shop", False, "keyword_rule"),
    ]
    conn.commit.assert_called_once()
