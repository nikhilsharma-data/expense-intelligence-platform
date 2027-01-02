"""Spreadsheet-safe CSV export helpers.

Text fields are escaped before export so values supplied by statement narrations
cannot be interpreted as spreadsheet formulas when opened in Excel or similar
applications. Numeric cells remain numeric, including negative transaction
amounts.
"""

from __future__ import annotations

import pandas as pd


_FORMULA_PREFIXES = ("=", "+", "-", "@")
_LEADING_DANGEROUS_CHARS = ("=", "+", "-", "@", "\t", "\r", "\n", "\v", "\f", "\uFEFF")


def neutralize_spreadsheet_formula(value):
    """Prefix formula-like or control-prefixed text with an apostrophe; leave non-text values intact."""
    if not isinstance(value, str) or not value:
        return value

    # Neutralize direct formula triggers and leading control/BOM characters even
    # when followed by ordinary text, plus formula triggers after leading whitespace.
    if value[0] in _LEADING_DANGEROUS_CHARS:
        return "'" + value
    significant = value.lstrip(" \t\r\n\v\f\uFEFF")
    if significant and significant[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def safe_csv_bytes(frame: pd.DataFrame) -> bytes:
    """Serialize a DataFrame as UTF-8 CSV with formula-like text neutralized."""
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("CSV export expects a pandas DataFrame")

    safe_frame = frame.copy()
    for column in safe_frame.columns:
        safe_frame[column] = safe_frame[column].map(
            neutralize_spreadsheet_formula
        )
    return safe_frame.to_csv(index=False).encode("utf-8")
