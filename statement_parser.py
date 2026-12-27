"""Conservative parsers for generic Indian statement exports.

No bank-specific layout is claimed as verified. Uncertain transaction rows
are rejected before the application can write or replace ledger data.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from math import isfinite
import re
import unicodedata

import pandas as pd


class StatementParseError(ValueError):
    """The uploaded statement cannot be normalized without guessing."""

    http_status = 422


class StatementFormatError(StatementParseError):
    """The upload is not a supported table export with usable headers."""

    http_status = 400


class StatementDependencyError(StatementParseError):
    """A declared parser engine needed for this file type is unavailable."""

    http_status = 500


class InvalidTransactionRowsError(StatementParseError):
    """One or more transaction rows cannot be imported without guessing."""

    def __init__(self, row_numbers):
        self.row_numbers = tuple(row_numbers)
        self.invalid_row_count = len(self.row_numbers)
        shown = ", ".join(map(str, self.row_numbers[:8]))
        suffix = "…" if self.invalid_row_count > 8 else ""
        super().__init__(f"Transaction rows {shown}{suffix} contain an invalid date, description, or signed amount.")


@dataclass
class StatementParseResult:
    transactions: list
    source_currency_hint: str
    rows_seen: int
    rows_skipped: int
    invalid_rows: list = field(default_factory=list)
    statement_period_start: date | None = None
    statement_period_end: date | None = None
    statement_period_source: str | None = None


DATE_ALIASES = {
    "transaction_date", "txn_date", "trans_date", "tran_date", "posting_date", "date",
    "value_date", "value_dt", "transaction_dt", "txn_dt",
}
DESCRIPTION_ALIASES = {
    "description", "narration", "particulars", "transaction_details",
    "details", "remarks", "merchant", "transaction_description",
}
AMOUNT_ALIASES = {"amount", "transaction_amount", "txn_amount", "amount_inr"}
DEBIT_ALIASES = {
    "debit", "debit_amount", "dr_amount", "withdrawal", "withdrawals",
    "withdrawal_amount", "withdrawal_amt", "debit_inr", "withdrawal_inr",
}
CREDIT_ALIASES = {
    "credit", "credit_amount", "cr_amount", "deposit", "deposits",
    "deposit_amount", "deposit_amt", "credit_inr", "deposit_inr",
}
TYPE_ALIASES = {"dr_cr", "cr_dr", "transaction_type", "type", "indicator"}
BALANCE_ALIASES = {
    "balance", "balance_inr", "balance_amount", "closing_balance",
    "available_balance", "ledger_balance", "running_balance",
}
REFERENCE_ALIASES = {
    "transaction_id", "txn_id", "reference", "reference_number",
    "transaction_reference", "source_transaction_id", "ref_no", "utr", "rrn", "cheque_ref_no",
}

CURRENCY_COLUMN_ALIASES = {"currency", "currency_code", "txn_currency", "transaction_currency", "ccy"}
_EMPTY = {"", "nan", "none", "nat", "<na>"}
_FOREIGN_CURRENCY_CODES = {"USD", "EUR", "GBP", "AUD", "CAD", "SGD", "AED", "JPY", "CNY", "CHF"}
_FOREIGN_CURRENCY_SYMBOLS = ("€", "£", "$", "¥")
_DIRECTION_MARKER_RE = re.compile(r"(?i)(?:^|[\s\d\)])(DR|CR)\s*$")
_HEADER_CURRENCY_CODE_RE = re.compile(r"(?:^|[\s(\[/_-])(INR|USD|EUR|GBP|AUD|CAD|SGD|AED|JPY|CNY|CHF)(?:$|[\s)\]/_-])", re.IGNORECASE)
_HEADER_RS_RE = re.compile(r"(?:^|[\s(\[/_-])(?:RS\.(?=[\s)\]/_-]|$)|RS(?=[)\]]))", re.IGNORECASE)
_METADATA_CURRENCY_LABEL_RE = re.compile(
    r"(?im)^\s*(?:account\s+|statement\s+|txn\s+|transaction\s+)?(?:currency|ccy)\s*[:=-]\s*([A-Za-z]{3})\b"
)
_PERIOD_DATE_PATTERN = (
    r"(?:\d{4}[-/]\d{2}[-/]\d{2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    r"|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"
)
_METADATA_PERIOD_LABEL_RE = re.compile(
    rf"(?im)^\s*(?:(?:account\s+)?statement\s+period|billing\s+period|statement\s+date\s+range|"
    rf"date\s+range|period\s+covered|for\s+the\s+period|statement\s+from|period)\b"
    rf"[\s:=-]*(?:from\s+)?({_PERIOD_DATE_PATTERN})\s*(?:to|through|till|until|[-–—])\s*({_PERIOD_DATE_PATTERN})\b"
)
_REPEATED_HEADER_VALUES = DATE_ALIASES | DESCRIPTION_ALIASES | AMOUNT_ALIASES | DEBIT_ALIASES | CREDIT_ALIASES | TYPE_ALIASES | REFERENCE_ALIASES


def normalize_header(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")


def _header_currency_signals(text):
    signals = set()
    raw = str(text or "")
    for match in _HEADER_CURRENCY_CODE_RE.finditer(raw):
        code = match.group(1).upper()
        signals.add("INR" if code == "INR" else "foreign")
    if any(symbol in raw for symbol in _FOREIGN_CURRENCY_SYMBOLS):
        signals.add("foreign")
    if "₹" in raw or _HEADER_RS_RE.search(raw):
        signals.add("INR")
    return signals


def currency_hint(text=None, *, column_headers=None, currency_values=None):
    """Infer currency only from reliable statement-level evidence.

    Arbitrary transaction narrations, merchant names, reference IDs, and HTML
    styling are intentionally excluded so strings like "RS" or "USD" inside a
    description do not fabricate currency certainty or false rejections.
    """
    signals = set()

    if currency_values is not None:
        non_empty = [str(value).strip().upper() for value in currency_values if not _is_empty(value)]
        if non_empty:
            distinct = set(non_empty)
            if distinct - {"INR"}:
                return "foreign"
            if len(non_empty) == len(currency_values):
                signals.add("INR")

    if column_headers is not None:
        for header in column_headers:
            signals |= _header_currency_signals(header)

    if text:
        for match in _METADATA_CURRENCY_LABEL_RE.finditer(str(text)):
            code = match.group(1).upper()
            if code == "INR":
                signals.add("INR")
            elif code in _FOREIGN_CURRENCY_CODES:
                signals.add("foreign")
            else:
                signals.add("foreign")
        # Also inspect standalone header-like lines (e.g., PDF table header lines).
        for line in str(text).splitlines():
            stripped = line.strip()
            if not stripped or re.match(r"^\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b", stripped):
                continue
            normalized_tokens = {normalize_header(token) for token in re.split(r"[\s,|/\t]+", stripped) if token.strip()}
            if normalized_tokens & (AMOUNT_ALIASES | DEBIT_ALIASES | CREDIT_ALIASES | {"amt", "dr", "cr"}):
                signals |= _header_currency_signals(stripped)

    if "foreign" in signals:
        return "foreign"
    if "INR" in signals:
        return "INR"
    return "unknown"


def _is_empty(value):
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip().lower() in _EMPTY


def parse_indian_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    for pattern in (
        "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y",
        "%d %b %Y", "%d %B %Y", "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def extract_statement_period(text):
    """Extract an explicit statement coverage period from metadata header lines.

    Never infers coverage from transaction dates. Returns ``(None, None)`` if
    no explicit period header is found, if parsed dates are invalid or inverted,
    or if multiple conflicting period intervals appear in the metadata.
    """
    if not text:
        return None, None
    matches = set()
    for match in _METADATA_PERIOD_LABEL_RE.finditer(str(text)):
        start_date = parse_indian_date(match.group(1))
        end_date = parse_indian_date(match.group(2))
        if start_date is None or end_date is None or end_date < start_date:
            return None, None
        matches.add((start_date, end_date))
    if len(matches) != 1:
        return None, None
    return next(iter(matches))


def parse_indian_amount(value):
    """Return a finite signed amount or None when its sign/format is ambiguous."""
    if isinstance(value, bool) or _is_empty(value):
        return None
    if isinstance(value, float) and not isfinite(value):
        return None
    text = str(value).strip().replace("₹", "")
    text = re.sub(r"(?i)\b(?:INR|RS\.?)\b", "", text).strip()
    parenthesized = text.startswith("(") and text.endswith(")")
    if parenthesized:
        text = text[1:-1].strip()
    marker_match = _DIRECTION_MARKER_RE.search(text)
    marker = marker_match.group(1).upper() if marker_match else None
    if marker_match:
        text = text[:marker_match.start(1)].strip()
    explicit_sign = text[0] if text[:1] in {"+", "-"} else None
    if explicit_sign:
        text = text[1:].strip()
    integer_part = text.split(".", 1)[0]
    if "," in integer_part and not (
        re.fullmatch(r"\d{1,3}(?:,\d{2})*,\d{3}", integer_part)
        or re.fullmatch(r"\d{1,3}(?:,\d{3})+", integer_part)
    ):
        return None
    text = text.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return None
    expected_negative = marker == "DR" if marker else parenthesized
    if explicit_sign == "-":
        if marker == "CR":
            return None
        expected_negative = True
    elif explicit_sign == "+":
        if marker == "DR" or parenthesized:
            return None
        expected_negative = False
    elif parenthesized and marker == "CR":
        return None
    try:
        amount = float(text)
    except (OverflowError, ValueError):
        return None
    if not isfinite(amount):
        return None
    return -amount if expected_negative else amount


def _column(columns, aliases):
    normalized = {normalize_header(column): column for column in columns}
    for alias in sorted(aliases):
        if alias in normalized:
            return normalized[alias]
    return None


def _marker_sign(value):
    marker = str(value or "").strip().upper()
    if marker in {"DR", "DEBIT", "WITHDRAWAL", "WITHDRAW", "D"}:
        return -1
    if marker in {"CR", "CREDIT", "DEPOSIT", "CRDT", "C"}:
        return 1
    return None


def _amount_direction_marker(value):
    match = _DIRECTION_MARKER_RE.search(str(value or "").strip())
    return match.group(1).upper() if match else None


def _has_statement_headers(frame):
    columns = {normalize_header(column) for column in frame.columns}
    return bool(columns & DATE_ALIASES) and bool(columns & DESCRIPTION_ALIASES) and bool(
        columns & AMOUNT_ALIASES or columns & DEBIT_ALIASES or columns & CREDIT_ALIASES
    )


def _parse_dataframe(frame, *, allow_invalid_rows=False, row_offset=0):
    if frame is None or frame.empty:
        raise StatementParseError("No transaction table was found in the statement.")
    frame = frame.copy()
    raw_columns = [str(column) for column in frame.columns]
    normalized = [normalize_header(column) for column in raw_columns]
    if not normalized or any(not name for name in normalized):
        raise StatementFormatError("The statement has blank or unsupported column headings.")
    normalized_set = set(normalized)
    # pandas mangles duplicate column labels with a literal ".1", ".2", ... suffix.
    # Legitimate columns such as "Amount_1" use an underscore and remain allowed.
    pandas_duplicate_names = any(
        (match := re.fullmatch(r"(.+)\.\d+", raw_name.strip())) is not None
        and normalize_header(match.group(1)) in normalized_set
        for raw_name in raw_columns
    )
    if len(normalized_set) != len(normalized) or pandas_duplicate_names:
        raise StatementFormatError("The statement has duplicate column names after header normalization.")
    frame.columns = normalized

    date_column = _column(frame.columns, DATE_ALIASES)
    description_column = _column(frame.columns, DESCRIPTION_ALIASES)
    amount_column = _column(frame.columns, AMOUNT_ALIASES)
    debit_column = _column(frame.columns, DEBIT_ALIASES)
    credit_column = _column(frame.columns, CREDIT_ALIASES)
    balance_column = _column(frame.columns, BALANCE_ALIASES)
    type_column = _column(frame.columns, TYPE_ALIASES)
    reference_column = _column(frame.columns, REFERENCE_ALIASES)
    if not date_column or not description_column:
        raise StatementFormatError("Required transaction date and description/narration columns were not recognized.")
    if not amount_column and not (debit_column or credit_column):
        if balance_column:
            raise StatementFormatError("A balance column is not a transaction amount; add a debit, credit, or amount column.")
        raise StatementFormatError("No amount, debit/withdrawal, or credit/deposit column was recognized.")

    transactions = []
    skipped = 0
    invalid_rows = []
    rows_seen = len(frame)
    for index, (_, row) in enumerate(frame.iterrows(), start=2 + row_offset):
        values = row.to_dict()
        if all(_is_empty(value) for value in values.values()):
            skipped += 1
            continue
        row_values = {normalize_header(value) for value in values.values() if not _is_empty(value)}
        if row_values and row_values <= _REPEATED_HEADER_VALUES:
            skipped += 1
            continue

        raw_date = values.get(date_column)
        raw_description = values.get(description_column)
        raw_amount = values.get(amount_column) if amount_column else None
        raw_debit = values.get(debit_column) if debit_column else None
        raw_credit = values.get(credit_column) if credit_column else None
        txn_date = parse_indian_date(raw_date)
        description = "" if _is_empty(raw_description) else str(raw_description).strip()
        reasons = []
        if txn_date is None:
            reasons.append("Date is missing or not recognized.")
        if not description:
            reasons.append("Description is missing.")
        raw_amount_for_review = raw_amount
        if not amount_column:
            raw_amount_for_review = raw_debit if not _is_empty(raw_debit) else raw_credit
        amount = None
        try:
            if debit_column or credit_column:
                debit = parse_indian_amount(raw_debit) if not _is_empty(raw_debit) else 0.0
                credit = parse_indian_amount(raw_credit) if not _is_empty(raw_credit) else 0.0
                if (
                    debit is None or credit is None or (debit != 0 and credit != 0)
                    or (not _is_empty(raw_debit) and _amount_direction_marker(raw_debit) == "CR")
                    or (not _is_empty(raw_credit) and _amount_direction_marker(raw_credit) == "DR")
                ):
                    raise ValueError
                if debit != 0:
                    amount = -abs(debit)
                elif credit != 0:
                    amount = abs(credit)
                elif amount_column and not _is_empty(raw_amount):
                    amount = parse_indian_amount(raw_amount)
                else:
                    raise ValueError
            else:
                amount = parse_indian_amount(raw_amount)
                if type_column and not _is_empty(values.get(type_column)):
                    sign = _marker_sign(values[type_column])
                    if sign is None or amount is None or (amount < 0 and sign > 0):
                        raise ValueError
                    amount = sign * abs(amount)
            if amount is None:
                raise ValueError
        except (TypeError, ValueError):
            reasons.append("Amount is missing, invalid, or has an ambiguous sign.")

        if reasons:
            invalid_rows.append({
                "row_number": index,
                "date": "" if _is_empty(raw_date) else str(raw_date).strip(),
                "description": description,
                "amount": "" if _is_empty(raw_amount_for_review) else str(raw_amount_for_review).strip(),
                "reasons": reasons,
                "reason": " ".join(reasons),
            })
            continue

        reference = values.get(reference_column) if reference_column else None
        transactions.append({
            "row_number": index,
            "date": txn_date,
            "description": description,
            "amount": round(float(amount), 2),
            "source_transaction_id": None if _is_empty(reference) else str(reference).strip(),
        })

    if invalid_rows and not allow_invalid_rows:
        raise InvalidTransactionRowsError([row["row_number"] for row in invalid_rows])
    skipped += len(invalid_rows)
    if not transactions and not invalid_rows:
        raise StatementParseError("No valid transactions were found in the statement.")
    return transactions, rows_seen, skipped, invalid_rows


def _read_frames(filename, content):
    extension = filename.rsplit(".", 1)[-1].lower()
    source = BytesIO(content)
    try:
        if extension == "csv":
            return [pd.read_csv(source, dtype=str, keep_default_na=False)]
        if extension == "tsv":
            return [pd.read_csv(source, sep="\t", dtype=str, keep_default_na=False)]
        if extension in {"xls", "xlsx"}:
            return [pd.read_excel(source, dtype=str, keep_default_na=False)]
        if extension in {"html", "htm"}:
            frames = pd.read_html(source)
            statement_frames = [frame for frame in frames if _has_statement_headers(frame)]
            if not statement_frames:
                raise StatementFormatError("No supported statement table was found in the HTML file.")
            return statement_frames
    except StatementParseError:
        raise
    except ImportError as exc:
        raise StatementDependencyError(f"The parser dependency for .{extension} files is not installed.") from exc
    except Exception as exc:
        raise StatementFormatError(f"The .{extension} statement could not be read.") from exc
    raise StatementFormatError("Unsupported file type. Use CSV, XLS, XLSX, TSV, HTML, or text-based PDF.")


def parse_statement_file(filename, content, *, maximum_rows=5000, allow_invalid_rows=False):
    """Parse a generic table export into validated, signed transaction rows."""
    frames = _read_frames(filename, content)
    header_names = []
    currency_values = []
    for frame in frames:
        header_names.extend(str(column) for column in frame.columns)
        currency_col = _column(frame.columns, CURRENCY_COLUMN_ALIASES)
        if currency_col is not None:
            currency_values.extend(frame[currency_col].tolist())
    hint = currency_hint(
        column_headers=header_names,
        currency_values=currency_values if currency_values else None,
    )
    transactions = []
    invalid_rows = []
    total_rows = 0
    total_skipped = 0
    for frame in frames:
        try:
            parsed, seen, skipped, invalid = _parse_dataframe(
                frame,
                allow_invalid_rows=allow_invalid_rows,
                row_offset=total_rows,
            )
        except StatementFormatError:
            if hint == "foreign":
                raise StatementParseError(
                    "This statement appears to use a non-INR currency. Foreign-currency conversion is not supported."
                ) from None
            raise
        transactions.extend(parsed)
        invalid_rows.extend(invalid)
        total_rows += seen
        total_skipped += skipped
    if len(transactions) > maximum_rows:
        raise StatementParseError(f"The statement exceeds the {maximum_rows:,}-transaction limit.")
    return StatementParseResult(transactions, hint, total_rows, total_skipped, invalid_rows)
