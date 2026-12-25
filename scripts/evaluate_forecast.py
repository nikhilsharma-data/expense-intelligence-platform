"""Reproduce the one-month rolling-origin forecast comparison from a CSV export.

Example:
    python scripts/evaluate_forecast.py path/to/transactions.csv --coverage 2026-01-01:2026-04-30
"""
import argparse
import csv
import json
from datetime import date
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analytics import monthly_spending_forecast


def parse_coverage_interval(value):
    """Parse one explicit START:END statement coverage interval in YYYY-MM-DD format."""
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise argparse.ArgumentTypeError(
            "Coverage interval must use START:END format (YYYY-MM-DD:YYYY-MM-DD)."
        )
    try:
        start_date = date.fromisoformat(parts[0].strip())
        end_date = date.fromisoformat(parts[1].strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Coverage interval dates must use YYYY-MM-DD format."
        ) from exc
    if end_date < start_date:
        raise argparse.ArgumentTypeError(
            "Coverage end date must be on or after the start date."
        )
    return (start_date, end_date)


def load_transaction_rows(csv_file):
    rows = []
    with open(csv_file, newline="", encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            try:
                rows.append((date.fromisoformat(row["date"][:10]), float(row["amount"])))
            except (KeyError, TypeError, ValueError):
                continue
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Example:\n"
            "  python scripts/evaluate_forecast.py path/to/transactions.csv "
            "--coverage 2026-01-01:2026-04-30\n"
            "Repeat --coverage for multiple non-contiguous statement periods."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("csv_file", help="CSV containing date and signed amount columns")
    parser.add_argument(
        "--coverage",
        dest="coverage_intervals",
        action="append",
        type=parse_coverage_interval,
        default=[],
        metavar="START:END",
        help=(
            "Explicit confirmed statement coverage interval (YYYY-MM-DD:YYYY-MM-DD). "
            "Repeat for multiple statement periods. Coverage is never inferred from transactions."
        ),
    )
    args = parser.parse_args(argv)
    if not args.coverage_intervals:
        parser.error(
            "At least one explicit --coverage START:END interval is required "
            "(for example: --coverage 2026-01-01:2026-04-30). "
            "Statement coverage is never inferred from transaction dates."
        )
    rows = load_transaction_rows(args.csv_file)
    print(json.dumps(monthly_spending_forecast(rows, coverage_intervals=args.coverage_intervals), indent=2))


if __name__ == "__main__":
    main()
