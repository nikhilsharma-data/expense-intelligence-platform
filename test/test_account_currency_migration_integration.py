"""Opt-in PostgreSQL integration tests for migration 003 (account currency).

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
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_003", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

migration_001 = _guard.migration
migration_002 = importlib.import_module("scripts.migrations.002_user_roles")
migration_003 = importlib.import_module("scripts.migrations.003_account_currency")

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
    """Use the existing exact-target URL, opt-in, and loopback validations."""
    return _guard._connect(schema)


@pytest.fixture
def migration_003_schema():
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
                "Safe migration-003 cleanup aborted; no cascading cleanup was performed"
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


def _seed_user(schema, email="existing@example.invalid"):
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


def _seed_transactions(schema, user_id):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount) "
                "VALUES (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)",
                (
                    user_id, date(2026, 1, 10), "Legacy Cafe", "Food", -125.50,
                    user_id, date(2026, 1, 15), "Legacy Salary", "Income", 5000.00,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def _transaction_snapshot(schema):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, user_id, date, description, category, amount::text "
                "FROM transactions ORDER BY id"
            )
            return cursor.fetchall()
    finally:
        connection.close()


def _column_state(schema, table, column):
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
                (schema, table, column),
            )
            return cursor.fetchone()
    finally:
        connection.close()


def _currency_checks(schema):
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT con.conname, pg_get_constraintdef(con.oid), con.convalidated
                   FROM pg_constraint AS con
                   JOIN pg_class AS relation ON relation.oid = con.conrelid
                   JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                   WHERE namespace.nspname = %s AND relation.relname = 'users'
                     AND con.contype = 'c'
                     AND pg_get_constraintdef(con.oid) ILIKE %s""",
                (schema, "%account_currency%"),
            )
            return cursor.fetchall()
    finally:
        connection.close()


def _user_currency(schema, user_id):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT account_currency FROM users WHERE id = %s",
                (user_id,),
            )
            return cursor.fetchone()[0]
    finally:
        connection.close()


def test_migration_003_preserves_null_defaults_inr_and_keeps_transactions_unchanged(
    migration_003_schema,
):
    schema = migration_003_schema
    existing_user_id = _seed_user(schema, email="legacy@example.invalid")
    _seed_transactions(schema, existing_user_id)
    transactions_before = _transaction_snapshot(schema)
    _apply_prerequisites(schema)

    _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") == (
        "text",
        "YES",
        "'INR'::text",
    )
    checks = _currency_checks(schema)
    assert len(checks) == 1
    name, definition, validated = checks[0]
    assert name == migration_003.CONSTRAINT_NAME
    assert validated is True
    assert migration_003._equivalent_currency_check(definition)
    # Existing account stays NULL with no automatic backfill.
    assert _user_currency(schema, existing_user_id) is None
    # Newly inserted user with omitted account_currency defaults to INR.
    new_user_id = _seed_user(schema, email="new-default@example.invalid")
    assert _user_currency(schema, new_user_id) == "INR"
    # Existing transaction rows are untouched.
    assert _transaction_snapshot(schema) == transactions_before


def test_migration_003_allows_explicit_null_and_inr_and_rejects_unsupported_values(
    migration_003_schema,
):
    schema = migration_003_schema
    _apply_prerequisites(schema)
    _apply(migration_003, schema)

    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (name, email, password_hash, account_currency) "
                "VALUES (%s, %s, %s, NULL) RETURNING id",
                ("Explicit Null", "null@example.invalid", "synthetic-hash"),
            )
            null_user_id = cursor.fetchone()[0]
            cursor.execute(
                "INSERT INTO users (name, email, password_hash, account_currency) "
                "VALUES (%s, %s, %s, 'INR') RETURNING id",
                ("Explicit INR", "inr@example.invalid", "synthetic-hash"),
            )
            inr_user_id = cursor.fetchone()[0]
        connection.commit()

        assert _user_currency(schema, null_user_id) is None
        assert _user_currency(schema, inr_user_id) == "INR"

        # Switching between NULL and INR is allowed.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE users SET account_currency = 'INR' WHERE id = %s",
                (null_user_id,),
            )
            cursor.execute(
                "UPDATE users SET account_currency = NULL WHERE id = %s",
                (inr_user_id,),
            )
        connection.commit()
        assert _user_currency(schema, null_user_id) == "INR"
        assert _user_currency(schema, inr_user_id) is None

        # Unsupported values (including wrong case) are rejected by the CHECK constraint.
        for bad_value in ("USD", "EUR", "inr"):
            with connection.cursor() as cursor:
                with pytest.raises(psycopg2.IntegrityError):
                    cursor.execute(
                        "INSERT INTO users (name, email, password_hash, account_currency) "
                        "VALUES (%s, %s, %s, %s)",
                        ("Bad Currency", f"bad-{bad_value}@example.invalid", "hash", bad_value),
                    )
            connection.rollback()

            with connection.cursor() as cursor:
                with pytest.raises(psycopg2.IntegrityError):
                    cursor.execute(
                        "UPDATE users SET account_currency = %s WHERE id = %s",
                        (bad_value, null_user_id),
                    )
            connection.rollback()

        assert _user_currency(schema, null_user_id) == "INR"
        assert _user_currency(schema, inr_user_id) is None
    finally:
        connection.close()


def test_migration_003_rerun_is_idempotent(migration_003_schema):
    schema = migration_003_schema
    legacy_user_id = _seed_user(schema, email="legacy@example.invalid")
    _seed_transactions(schema, legacy_user_id)
    transactions_before = _transaction_snapshot(schema)
    _apply_prerequisites(schema)

    _apply(migration_003, schema)
    inr_user_id = _seed_user(schema, email="inr@example.invalid")
    _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") == (
        "text",
        "YES",
        "'INR'::text",
    )
    checks = _currency_checks(schema)
    assert len(checks) == 1
    assert checks[0][2] is True
    assert _user_currency(schema, legacy_user_id) is None
    assert _user_currency(schema, inr_user_id) == "INR"
    assert _transaction_snapshot(schema) == transactions_before


def test_migration_003_validates_existing_unvalidated_equivalent_check(migration_003_schema):
    schema = migration_003_schema
    user_id = _seed_user(schema)
    _apply_prerequisites(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users ADD COLUMN account_currency TEXT NULL")
            cursor.execute(
                sql.SQL(
                    "ALTER TABLE users ADD CONSTRAINT {} "
                    "CHECK (account_currency IS NULL OR account_currency = 'INR') NOT VALID"
                ).format(sql.Identifier(migration_003.CONSTRAINT_NAME))
            )
        connection.commit()
    finally:
        connection.close()

    _apply(migration_003, schema)

    checks = _currency_checks(schema)
    assert len(checks) == 1
    assert checks[0][0] == migration_003.CONSTRAINT_NAME
    assert checks[0][2] is True
    assert _column_state(schema, "users", "account_currency") == (
        "text",
        "YES",
        "'INR'::text",
    )
    assert _user_currency(schema, user_id) is None


def test_migration_003_requires_migration_001_before_applying(migration_003_schema):
    schema = migration_003_schema
    _apply(migration_002, schema)

    with pytest.raises(migration_003.MigrationError, match="apply migration 001 first"):
        _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") is None
    assert _currency_checks(schema) == []


def test_migration_003_requires_cascading_ownership_fk(migration_003_schema):
    schema = migration_003_schema
    _apply(migration_002, schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE transactions ALTER COLUMN user_id SET NOT NULL")
            cursor.execute(
                "ALTER TABLE transactions ADD CONSTRAINT restricted_user_fk "
                "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT"
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_003.MigrationError, match="apply migration 001 first"):
        _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") is None
    assert _currency_checks(schema) == []


def test_migration_003_requires_migration_002_before_applying(migration_003_schema):
    schema = migration_003_schema
    _apply(migration_001, schema)

    with pytest.raises(migration_003.MigrationError, match="apply migration 002 first"):
        _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") is None
    assert _currency_checks(schema) == []


@pytest.mark.parametrize(
    ("column_ddl", "expected_state"),
    [
        (
            "ALTER TABLE users ADD COLUMN account_currency VARCHAR(10) NULL",
            ("character varying", "YES", None),
        ),
        (
            "ALTER TABLE users ADD COLUMN account_currency TEXT NOT NULL DEFAULT 'INR'",
            ("text", "NO", "'INR'::text"),
        ),
    ],
)
def test_migration_003_rejects_incompatible_currency_column(
    migration_003_schema, column_ddl, expected_state
):
    schema = migration_003_schema
    _apply_prerequisites(schema)
    user_id = _seed_user(schema)
    _seed_transactions(schema, user_id)
    transactions_before = _transaction_snapshot(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(column_ddl)
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_003.MigrationError, match="nullable TEXT"):
        _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") == expected_state
    assert _currency_checks(schema) == []
    assert _transaction_snapshot(schema) == transactions_before


def test_migration_003_rolls_back_on_unsupported_existing_currency_value(
    migration_003_schema,
):
    schema = migration_003_schema
    _apply_prerequisites(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users ADD COLUMN account_currency TEXT NULL")
            cursor.execute(
                "INSERT INTO users (name, email, password_hash, account_currency) "
                "VALUES (%s, %s, %s, NULL), (%s, %s, %s, 'INR'), (%s, %s, %s, 'USD') "
                "RETURNING id, account_currency",
                (
                    "Null User", "null@example.invalid", "hash",
                    "INR User", "inr@example.invalid", "hash",
                    "USD User", "usd@example.invalid", "hash",
                ),
            )
            seeded = cursor.fetchall()
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_003.MigrationError, match="1 unsupported account currency"):
        _apply(migration_003, schema)

    # Default alteration and constraint addition were rolled back completely.
    assert _column_state(schema, "users", "account_currency") == ("text", "YES", None)
    assert _currency_checks(schema) == []
    for user_id, expected_currency in seeded:
        assert _user_currency(schema, user_id) == expected_currency


def test_migration_003_rejects_conflicting_currency_check_without_partial_changes(
    migration_003_schema,
):
    schema = migration_003_schema
    _apply_prerequisites(schema)
    user_id = _seed_user(schema)
    _seed_transactions(schema, user_id)
    transactions_before = _transaction_snapshot(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users ADD COLUMN account_currency TEXT NULL")
            cursor.execute(
                "ALTER TABLE users ADD CONSTRAINT unexpected_currency_check "
                "CHECK (account_currency <> 'USD')"
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_003.MigrationError, match="conflicting"):
        _apply(migration_003, schema)

    assert _column_state(schema, "users", "account_currency") == ("text", "YES", None)
    checks = _currency_checks(schema)
    assert len(checks) == 1
    assert checks[0][0] == "unexpected_currency_check"
    assert _user_currency(schema, user_id) is None
    assert _transaction_snapshot(schema) == transactions_before
