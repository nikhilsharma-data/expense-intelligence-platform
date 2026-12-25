"""Mocked unit tests for migration 005 (statement coverage)."""

import importlib
from unittest.mock import MagicMock

import psycopg2
import pytest

migration_005 = importlib.import_module("scripts.migrations.005_statement_coverage")


class _RecordingCursor:
    def __init__(self, *, fetchone_values=None, fetchall_values=None):
        self.executed = []
        self._fetchone_values = list(fetchone_values or [])
        self._fetchall_values = list(fetchall_values or [])

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        self.executed.append((str(query), params))

    def fetchone(self):
        if self._fetchone_values:
            return self._fetchone_values.pop(0)
        return None

    def fetchall(self):
        if self._fetchall_values:
            return self._fetchall_values.pop(0)
        return []


class _RecordingConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = 0
        self.entered = False
        self.committed = False
        self.rolled_back = False

    def get_transaction_status(self):
        return psycopg2.extensions.TRANSACTION_STATUS_IDLE

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.committed = True
        else:
            self.rolled_back = True
        return False

    def cursor(self):
        return self._cursor


_BASE_PREREQ_FETCHALLS = [
    [("users",), ("transactions",)],
    [
        ("users", "id", "integer", "NO", "nextval('users_id_seq'::regclass)"),
        ("users", "role", "text", "NO", "'user'::text"),
        ("users", "is_active", "boolean", "NO", "true"),
        ("users", "token_version", "integer", "NO", "0"),
        ("users", "account_currency", "text", "YES", "'INR'::text"),
        ("transactions", "user_id", "integer", "NO", None),
        ("transactions", "date", "date", "YES", None),
        ("transactions", "category", "text", "YES", None),
    ],
    [
        ("CHECK ((role = ANY (ARRAY['user'::text, 'admin'::text])))", True),
        ("CHECK (((account_currency IS NULL) OR (account_currency = 'INR'::text)))", True),
    ],
    [
        ("source_transaction_id", "text", "YES", None),
        ("normalized_merchant", "text", "YES", None),
        ("needs_categorization", "boolean", "NO", "false"),
        ("categorization_source", "text", "YES", None),
    ],
    [
        (
            "CHECK (((categorization_source IS NULL) OR "
            "(categorization_source = ANY (ARRAY['keyword_rule'::text, 'merchant_rule'::text, "
            "'manual'::text, 'fallback'::text]))))",
            True,
        ),
    ],
]

_VALID_COVERAGE_COLUMNS = [
    ("id", "bigint", "NO"),
    ("user_id", "integer", "NO"),
    ("period_start", "date", "NO"),
    ("period_end", "date", "NO"),
    ("source", "text", "NO"),
    ("created_at", "timestamp with time zone", "NO"),
]

_VALID_COVERAGE_CONSTRAINTS = [
    ("f", "c", True, ["user_id"], ["id"], "users", "public"),
]

_VALID_ORDER_CHECKS = [
    ("user_statement_coverage_period_order_check", "CHECK ((period_end >= period_start))", True),
]
_VALID_SOURCE_CHECKS = [
    (
        "user_statement_coverage_source_supported_check",
        "CHECK ((source = ANY (ARRAY['extracted_metadata'::text, 'user_confirmed'::text])))",
        True,
    ),
]


def test_constraint_equivalence_helpers_accept_not_valid_and_reject_conflicts():
    assert migration_005._equivalent_period_order_check("CHECK (period_end >= period_start)")
    assert migration_005._equivalent_period_order_check("CHECK (period_start <= period_end) NOT VALID")
    assert not migration_005._equivalent_period_order_check("CHECK (period_end > period_start)")
    assert not migration_005._equivalent_period_order_check("CHECK (period_end >= '2026-01-01')")

    assert migration_005._equivalent_coverage_source_check(
        "CHECK (source IN ('extracted_metadata', 'user_confirmed'))"
    )
    assert migration_005._equivalent_coverage_source_check(
        "CHECK ((source = ANY (ARRAY['user_confirmed'::text, 'extracted_metadata'::text]))) NOT VALID"
    )
    assert not migration_005._equivalent_coverage_source_check(
        "CHECK (source <> 'inferred')"
    )
    assert not migration_005._equivalent_coverage_source_check(
        "CHECK (source IN ('extracted_metadata', 'user_confirmed', 'inferred'))"
    )


def test_apply_migration_005_creates_coverage_table_without_inferring_or_touching_batches():
    cursor = _RecordingCursor(
        fetchone_values=[(True,), ("user_merchant_rules",), (0,), (0,)],
        fetchall_values=[
            *_BASE_PREREQ_FETCHALLS,
            _VALID_COVERAGE_COLUMNS,
            _VALID_COVERAGE_CONSTRAINTS,
            _VALID_ORDER_CHECKS,
            _VALID_SOURCE_CHECKS,
        ],
    )
    connection = _RecordingConnection(cursor)

    migration_005.apply_migration(connection, "public")

    assert connection.committed is True
    assert connection.rolled_back is False
    sql_text = "\n".join(query for query, _ in cursor.executed)
    assert "user_statement_coverage" in sql_text
    assert "user_import_batches" not in sql_text
    assert "currency_code" not in sql_text
    assert "DELETE FROM" not in sql_text
    assert "UPDATE " not in sql_text
    assert "INSERT INTO" not in sql_text
    assert "account_currency" in sql_text  # read-only prerequisite check only
    assert "ALTER TABLE" not in sql_text  # existing valid checks need no extra ALTER


def test_apply_migration_005_validates_unvalidated_equivalent_constraints_in_place():
    cursor = _RecordingCursor(
        fetchone_values=[(True,), ("user_merchant_rules",), (0,), (0,)],
        fetchall_values=[
            *_BASE_PREREQ_FETCHALLS,
            _VALID_COVERAGE_COLUMNS,
            _VALID_COVERAGE_CONSTRAINTS,
            [("ck_order", "CHECK (period_end >= period_start) NOT VALID", False)],
            [("ck_source", "CHECK (source IN ('extracted_metadata', 'user_confirmed')) NOT VALID", False)],
        ],
    )
    connection = _RecordingConnection(cursor)

    migration_005.apply_migration(connection, "public")

    sql_text = "\n".join(query for query, _ in cursor.executed)
    assert "VALIDATE CONSTRAINT" in sql_text
    assert "ck_order" in sql_text
    assert "ck_source" in sql_text
    assert connection.committed is True


def test_apply_migration_005_fails_closed_when_migration_004_missing_or_data_invalid():
    # Missing user_merchant_rules table (migration 004 prerequisite)
    cursor = _RecordingCursor(
        fetchone_values=[(True,), None],
        fetchall_values=_BASE_PREREQ_FETCHALLS[:4],
    )
    connection = _RecordingConnection(cursor)
    with pytest.raises(migration_005.MigrationError, match="user_merchant_rules"):
        migration_005.apply_migration(connection, "public")
    assert connection.rolled_back is True
    assert connection.committed is False

    # Existing row with period_end < period_start
    cursor = _RecordingCursor(
        fetchone_values=[(True,), ("user_merchant_rules",), (1,)],
        fetchall_values=[*_BASE_PREREQ_FETCHALLS, _VALID_COVERAGE_COLUMNS],
    )
    connection = _RecordingConnection(cursor)
    with pytest.raises(migration_005.MigrationError, match="period_end < period_start"):
        migration_005.apply_migration(connection, "public")
    assert connection.rolled_back is True

    # Conflicting source check constraint
    cursor = _RecordingCursor(
        fetchone_values=[(True,), ("user_merchant_rules",), (0,), (0,)],
        fetchall_values=[
            *_BASE_PREREQ_FETCHALLS,
            _VALID_COVERAGE_COLUMNS,
            _VALID_COVERAGE_CONSTRAINTS,
            _VALID_ORDER_CHECKS,
            [("bad_source", "CHECK (source <> 'x')", True)],
        ],
    )
    connection = _RecordingConnection(cursor)
    with pytest.raises(migration_005.MigrationError, match="conflicting user_statement_coverage.source"):
        migration_005.apply_migration(connection, "public")
    assert connection.rolled_back is True


def test_apply_migration_005_requires_explicit_schema_and_idle_connection():
    conn = _RecordingConnection(_RecordingCursor())
    with pytest.raises(migration_005.MigrationError, match="non-empty PostgreSQL schema"):
        migration_005.apply_migration(conn, "")

    busy = MagicMock()
    busy.closed = 0
    busy.get_transaction_status.return_value = psycopg2.extensions.TRANSACTION_STATUS_INTRANS
    with pytest.raises(migration_005.MigrationError, match="idle connection"):
        migration_005.apply_migration(busy, "public")
