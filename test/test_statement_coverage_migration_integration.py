"""Opt-in PostgreSQL integration tests for migration 005 (statement coverage).

All connections delegate to migration 001's existing guarded test connector
(exact localhost:5432/expense_intelligence_test validation, loopback check,
forbidden libpq override rejection, and empty public-schema precondition).
No dotenv or application database configuration is loaded by this module.
"""

from datetime import date
import importlib
import importlib.util
import os
import re
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2 import sql


_guard_path = Path(__file__).with_name("test_transaction_ownership_migration.py")
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_005", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

migration_001 = _guard.migration
migration_002 = importlib.import_module("scripts.migrations.002_user_roles")
migration_003 = importlib.import_module("scripts.migrations.003_account_currency")
migration_004 = importlib.import_module("scripts.migrations.004_merchant_rules_and_import_metadata")
migration_005 = importlib.import_module("scripts.migrations.005_statement_coverage")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_POSTGRES_INTEGRATION") != "1",
        reason="Set RUN_POSTGRES_INTEGRATION=1 to run PostgreSQL integration tests",
    ),
    pytest.mark.skipif(
        os.getenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP") != "1",
        reason="Set ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1 to create isolated test objects",
    ),
]


def _connect(schema=None):
    return _guard._connect(schema)


@pytest.fixture
def migration_005_schema():
    """Create an isolated random schema containing legacy base tables."""
    schema = f"expense_mig_{uuid.uuid4().hex}"
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            )
            if cursor.fetchone()[0] != 0:
                raise RuntimeError("Refusing setup because public schema is not empty")
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            cursor.execute(
                """CREATE TABLE users (
                       id SERIAL PRIMARY KEY,
                       name TEXT NOT NULL,
                       email TEXT UNIQUE NOT NULL,
                       password_hash TEXT NOT NULL,
                       token_version INTEGER NOT NULL DEFAULT 0
                   )"""
            )
            cursor.execute(
                """CREATE TABLE transactions (
                       id SERIAL PRIMARY KEY,
                       user_id INTEGER,
                       date DATE,
                       description TEXT,
                       category TEXT,
                       amount NUMERIC
                   )"""
            )
            cursor.execute("CREATE INDEX idx_transactions_user_id ON transactions(user_id)")
        connection.commit()
    except Exception:
        connection.rollback()
        connection.close()
        raise
    connection.close()

    try:
        yield schema
    finally:
        cleanup = _connect()
        try:
            with cleanup.cursor() as cursor:
                if not re.fullmatch(r"expense_mig_[0-9a-f]{32}", schema):
                    raise RuntimeError("Refusing cleanup for unexpected migration-test schema")
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.user_statement_coverage").format(sql.Identifier(schema))
                )
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.user_merchant_rules").format(sql.Identifier(schema))
                )
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.transactions").format(sql.Identifier(schema))
                )
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.users").format(sql.Identifier(schema))
                )
                # No CASCADE: unexpected objects or dependencies abort cleanup.
                cursor.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise RuntimeError(
                "Safe migration-005 cleanup aborted; no cascading cleanup was performed"
            ) from None
        finally:
            cleanup.close()


def _apply(migration, schema):
    connection = _connect()
    try:
        migration.apply_migration(connection, schema)
    finally:
        connection.close()


def _apply_prerequisites(schema):
    _apply(migration_001, schema)
    _apply(migration_002, schema)
    _apply(migration_003, schema)
    _apply(migration_004, schema)


def _seed_user(schema, email="user@example.invalid"):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (name, email, password_hash) "
                "VALUES (%s, %s, %s) RETURNING id",
                ("Synthetic User", email, "synthetic-hash"),
            )
            user_id = cursor.fetchone()[0]
        connection.commit()
        return user_id
    finally:
        connection.close()


def test_migration_005_applies_idempotently_and_preserves_existing_data(migration_005_schema):
    _apply_prerequisites(migration_005_schema)
    user_id = _seed_user(migration_005_schema)
    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount) "
                "VALUES (%s, %s, %s, %s, %s)",
                (user_id, date(2026, 1, 10), "Cafe", "Food", -100.00),
            )
            cur.execute(
                "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                "VALUES (%s, %s, %s, %s)",
                (user_id, "cafe", "Cafe", "Food"),
            )
        conn.commit()
    finally:
        conn.close()

    _apply(migration_005, migration_005_schema)
    _apply(migration_005, migration_005_schema)  # idempotent rerun

    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            # Never infers coverage from existing transaction dates.
            cur.execute("SELECT count(*) FROM user_statement_coverage")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT date, description, category, amount FROM transactions WHERE user_id = %s", (user_id,))
            assert len(cur.fetchall()) == 1
            cur.execute("SELECT account_currency FROM users WHERE id = %s", (user_id,))
            assert cur.fetchone()[0] == "INR"
            cur.execute("SELECT count(*) FROM user_merchant_rules WHERE user_id = %s", (user_id,))
            assert cur.fetchone()[0] == 1
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = 'user_import_batches'",
                (migration_005_schema,),
            )
            assert cur.fetchone() is None
    finally:
        conn.close()


def test_migration_005_rejects_missing_migration_004_prerequisite(migration_005_schema):
    _apply(migration_001, migration_005_schema)
    _apply(migration_002, migration_005_schema)
    _apply(migration_003, migration_005_schema)

    with pytest.raises(migration_005.MigrationError, match="migration 004"):
        _apply(migration_005, migration_005_schema)

    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = 'user_statement_coverage'",
                (migration_005_schema,),
            )
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()


def test_migration_005_enforces_period_order_source_and_cascade_delete(migration_005_schema):
    _apply_prerequisites(migration_005_schema)
    _apply(migration_005, migration_005_schema)
    user_a = _seed_user(migration_005_schema, "a@example.invalid")
    user_b = _seed_user(migration_005_schema, "b@example.invalid")

    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            # Inverted period rejected
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                    "VALUES (%s, %s, %s, 'user_confirmed')",
                    (user_a, date(2026, 2, 1), date(2026, 1, 31)),
                )
            conn.rollback()

            # Unsupported source rejected
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                    "VALUES (%s, %s, %s, 'inferred')",
                    (user_a, date(2026, 1, 1), date(2026, 1, 31)),
                )
            conn.rollback()

            # Zero-transaction coverage allowed for both users
            cur.execute(
                "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                "VALUES (%s, %s, %s, 'user_confirmed')",
                (user_a, date(2026, 1, 1), date(2026, 1, 31)),
            )
            cur.execute(
                "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                "VALUES (%s, %s, %s, 'extracted_metadata')",
                (user_b, date(2026, 2, 1), date(2026, 2, 28)),
            )
            conn.commit()

            # Cascading delete removes only deleted user's coverage
            cur.execute("DELETE FROM users WHERE id = %s", (user_a,))
            conn.commit()
            cur.execute("SELECT user_id, period_start, period_end, source FROM user_statement_coverage")
            assert cur.fetchall() == [(user_b, date(2026, 2, 1), date(2026, 2, 28), "extracted_metadata")]
    finally:
        conn.close()


def test_migration_005_rolls_back_on_conflicting_existing_schema(migration_005_schema):
    _apply_prerequisites(migration_005_schema)
    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE user_statement_coverage ("
                "id BIGSERIAL PRIMARY KEY, "
                "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
                "period_start DATE NOT NULL, "
                "period_end DATE NOT NULL, "
                "source TEXT NOT NULL, "
                "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                "CHECK (source <> 'bogus')"
                ")"
            )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(migration_005.MigrationError, match="conflicting user_statement_coverage.source"):
        _apply(migration_005, migration_005_schema)


def test_migration_005_atomic_replace_and_rollback_preserve_coverage(migration_005_schema):
    _apply_prerequisites(migration_005_schema)
    _apply(migration_005, migration_005_schema)
    user_a = _seed_user(migration_005_schema, "a@example.invalid")
    user_b = _seed_user(migration_005_schema, "b@example.invalid")

    conn = _connect(migration_005_schema)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                "VALUES (%s, %s, %s, 'user_confirmed')",
                (user_a, date(2026, 1, 1), date(2026, 1, 31)),
            )
            cur.execute(
                "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                "VALUES (%s, %s, %s, 'user_confirmed')",
                (user_b, date(2026, 1, 1), date(2026, 1, 31)),
            )
        conn.commit()

        # Simulate failed replacement write; rollback restores user_a's coverage.
        with conn.cursor() as replace_cur:
            replace_cur.execute(
                "DELETE FROM user_statement_coverage WHERE user_id = %s",
                (user_a,),
            )
            assert replace_cur.rowcount == 1
            with pytest.raises(psycopg2.errors.CheckViolation):
                replace_cur.execute(
                    "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                    "VALUES (%s, %s, %s, 'invalid_source')",
                    (user_a, date(2026, 2, 1), date(2026, 2, 28)),
                )
        conn.rollback()
    finally:
        conn.close()

    verify_conn = _connect(migration_005_schema)
    try:
        with verify_conn.cursor() as verify_cur:
            verify_cur.execute(
                "SELECT user_id, period_start, period_end, source "
                "FROM user_statement_coverage ORDER BY user_id"
            )
            assert verify_cur.fetchall() == [
                (user_a, date(2026, 1, 1), date(2026, 1, 31), "user_confirmed"),
                (user_b, date(2026, 1, 1), date(2026, 1, 31), "user_confirmed"),
            ]
    finally:
        verify_conn.close()
