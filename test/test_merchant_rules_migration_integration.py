"""Opt-in PostgreSQL integration tests for migration 004 (merchant rules).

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
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_004", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

migration_001 = _guard.migration
migration_002 = importlib.import_module("scripts.migrations.002_user_roles")
migration_003 = importlib.import_module("scripts.migrations.003_account_currency")
migration_004 = importlib.import_module("scripts.migrations.004_merchant_rules_and_import_metadata")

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
def migration_004_schema():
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
                "Safe migration-004 cleanup aborted; no cascading cleanup was performed"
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


def _seed_user(schema, email="user@example.invalid", account_currency=None):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            if account_currency is None:
                cursor.execute(
                    "INSERT INTO users (name, email, password_hash) "
                    "VALUES (%s, %s, %s) RETURNING id",
                    ("Synthetic User", email, "synthetic-hash"),
                )
            else:
                cursor.execute(
                    "INSERT INTO users (name, email, password_hash, account_currency) "
                    "VALUES (%s, %s, %s, %s) RETURNING id",
                    ("Synthetic User", email, "synthetic-hash", account_currency),
                )
            user_id = cursor.fetchone()[0]
        connection.commit()
        return user_id
    finally:
        connection.close()


def _seed_mixed_transactions(schema, user_id):
    rows = [
        (user_id, date(2026, 1, 1), "Swiggy", "Food", -300.00),
        (user_id, date(2026, 1, 2), "Mystery 1", "Others", -50.00),
        (user_id, date(2026, 1, 3), "Mystery 2", " Others ", -25.00),
        (user_id, date(2026, 1, 4), "Null Cat", None, -10.00),
        (user_id, date(2026, 1, 5), "Empty Cat", "", -15.00),
        (user_id, date(2026, 1, 6), "Blank Cat", "   ", -20.00),
    ]
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            for row in rows:
                cursor.execute(
                    "INSERT INTO transactions (user_id, date, description, category, amount) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    row,
                )
        connection.commit()
    finally:
        connection.close()


def _transaction_rows(schema):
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


def _table_exists(schema, table_name):
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = %s AND table_type = 'BASE TABLE')",
                (schema, table_name),
            )
            return bool(cursor.fetchone()[0])
    finally:
        connection.close()


def test_migration_004_applies_flags_historical_rows_and_preserves_currency(migration_004_schema):
    schema = migration_004_schema
    legacy_user = _seed_user(schema, email="legacy@example.invalid")
    _seed_mixed_transactions(schema, legacy_user)
    before_rows = _transaction_rows(schema)
    _apply_prerequisites(schema)
    inr_user = _seed_user(schema, email="inr@example.invalid", account_currency="INR")

    _apply(migration_004, schema)

    assert _transaction_rows(schema) == before_rows
    assert _table_exists(schema, "user_merchant_rules") is True
    assert _table_exists(schema, "user_import_batches") is False

    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = %s AND column_name = 'currency_code'",
                (schema,),
            )
            assert cursor.fetchone()[0] == 0

            cursor.execute(
                "SELECT description, category, needs_categorization, categorization_source "
                "FROM transactions ORDER BY id"
            )
            flagged = cursor.fetchall()
            assert flagged == [
                ("Swiggy", "Food", False, None),
                ("Mystery 1", "Others", True, None),
                ("Mystery 2", " Others ", True, None),
                ("Null Cat", None, True, None),
                ("Empty Cat", "", True, None),
                ("Blank Cat", "   ", True, None),
            ]

            cursor.execute(
                "SELECT id, account_currency FROM users WHERE id IN (%s, %s) ORDER BY id",
                (legacy_user, inr_user),
            )
            assert cursor.fetchall() == [(legacy_user, None), (inr_user, "INR")]
    finally:
        connection.close()


def test_migration_004_enforces_source_category_uniqueness_and_cascade(migration_004_schema):
    schema = migration_004_schema
    _apply_prerequisites(schema)
    _apply(migration_004, schema)
    user_one = _seed_user(schema, email="one@example.invalid")
    user_two = _seed_user(schema, email="two@example.invalid")

    connection = _connect(schema)
    try:
        # All categorization_source values accepted; invalid/wrong-case rejected.
        for source in (None, *migration_004.CATEGORIZATION_SOURCES):
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO transactions (user_id, description, category, amount, categorization_source) "
                    "VALUES (%s, 'Test', 'Food', -10, %s)",
                    (user_one, source),
                )
            connection.commit()

        for bad_source in ("invalid", "MANUAL"):
            with connection.cursor() as cursor:
                with pytest.raises(psycopg2.IntegrityError):
                    cursor.execute(
                        "INSERT INTO transactions (user_id, description, category, amount, categorization_source) "
                        "VALUES (%s, 'Bad', 'Food', -10, %s)",
                        (user_one, bad_source),
                    )
            connection.rollback()

        # All 19 supported categories accepted; unsupported/wrong-case/blank rejected.
        for idx, category in enumerate(migration_004.SUPPORTED_CATEGORIES):
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                    "VALUES (%s, %s, %s, %s)",
                    (user_one, f"merchant-{idx}", f"Merchant {idx}", category),
                )
            connection.commit()

        # Same merchant key allowed for a different user.
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                "VALUES (%s, 'merchant-0', 'Merchant 0', 'Groceries')",
                (user_two,),
            )
        connection.commit()

        # Duplicate (user_id, normalized_merchant) rejected.
        with connection.cursor() as cursor:
            with pytest.raises(psycopg2.IntegrityError):
                cursor.execute(
                    "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                    "VALUES (%s, 'merchant-0', 'Duplicate', 'Food')",
                    (user_one,),
                )
        connection.rollback()

        for bad_category in ("Travel", "food"):
            with connection.cursor() as cursor:
                with pytest.raises(psycopg2.IntegrityError):
                    cursor.execute(
                        "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                        "VALUES (%s, 'bad-cat', 'Bad Cat', %s)",
                        (user_one, bad_category),
                    )
            connection.rollback()

        for norm, display in (("   ", "Shop"), ("shop", "   ")):
            with connection.cursor() as cursor:
                with pytest.raises(psycopg2.IntegrityError):
                    cursor.execute(
                        "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                        "VALUES (%s, %s, %s, 'Food')",
                        (user_one, norm, display),
                    )
            connection.rollback()

        # Deleting user_one cascades only user_one's rules.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM users WHERE id = %s", (user_one,))
            cursor.execute("SELECT user_id, normalized_merchant FROM user_merchant_rules")
            assert cursor.fetchall() == [(user_two, "merchant-0")]
        connection.commit()
    finally:
        connection.close()


def test_migration_004_rerun_is_idempotent_and_preserves_reviewed_flag(migration_004_schema):
    schema = migration_004_schema
    user_id = _seed_user(schema)
    _seed_mixed_transactions(schema, user_id)
    _apply_prerequisites(schema)

    _apply(migration_004, schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE transactions SET needs_categorization = FALSE WHERE description = 'Mystery 1'"
            )
        connection.commit()
    finally:
        connection.close()

    _apply(migration_004, schema)

    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT needs_categorization FROM transactions WHERE description = 'Mystery 1'"
            )
            assert cursor.fetchone()[0] is False
            cursor.execute(
                "SELECT count(*) FROM pg_constraint AS c "
                "JOIN pg_class AS t ON t.oid = c.conrelid "
                "JOIN pg_namespace AS ns ON ns.oid = t.relnamespace "
                "WHERE ns.nspname = %s AND t.relname = 'transactions' AND c.contype = 'c'",
                (schema,),
            )
            assert cursor.fetchone()[0] == 1
    finally:
        connection.close()


def test_migration_004_validates_existing_unvalidated_constraints_in_place(migration_004_schema):
    schema = migration_004_schema
    _apply_prerequisites(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE transactions ADD COLUMN categorization_source TEXT NULL")
            cursor.execute(
                sql.SQL(
                    "ALTER TABLE transactions ADD CONSTRAINT {} "
                    "CHECK (categorization_source IS NULL OR categorization_source IN "
                    "('keyword_rule', 'merchant_rule', 'manual', 'fallback')) NOT VALID"
                ).format(sql.Identifier(migration_004.CATEGORIZATION_SOURCE_CONSTRAINT))
            )
        connection.commit()
    finally:
        connection.close()

    _apply(migration_004, schema)

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT c.conname, c.convalidated FROM pg_constraint AS c "
                "JOIN pg_class AS t ON t.oid = c.conrelid "
                "JOIN pg_namespace AS ns ON ns.oid = t.relnamespace "
                "WHERE ns.nspname = %s AND t.relname = 'transactions' AND c.contype = 'c'",
                (schema,),
            )
            assert cursor.fetchall() == [(migration_004.CATEGORIZATION_SOURCE_CONSTRAINT, True)]
    finally:
        connection.close()


def test_migration_004_requires_prerequisites_001_002_and_003(migration_004_schema):
    schema = migration_004_schema
    with pytest.raises(migration_004.MigrationError, match="apply migration 001 first"):
        _apply(migration_004, schema)
    assert _table_exists(schema, "user_merchant_rules") is False

    _apply(migration_001, schema)
    with pytest.raises(migration_004.MigrationError, match="apply migration 002 first"):
        _apply(migration_004, schema)
    assert _table_exists(schema, "user_merchant_rules") is False

    _apply(migration_002, schema)
    with pytest.raises(migration_004.MigrationError, match="apply migration 003 first"):
        _apply(migration_004, schema)
    assert _table_exists(schema, "user_merchant_rules") is False


def test_migration_004_rolls_back_on_invalid_existing_source_value(migration_004_schema):
    schema = migration_004_schema
    user_id = _seed_user(schema)
    _seed_mixed_transactions(schema, user_id)
    _apply_prerequisites(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE transactions ADD COLUMN categorization_source TEXT NULL")
            cursor.execute(
                "UPDATE transactions SET categorization_source = 'unknown' WHERE description = 'Swiggy'"
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_004.MigrationError, match="1 unsupported transactions.categorization_source"):
        _apply(migration_004, schema)

    assert _table_exists(schema, "user_merchant_rules") is False
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = 'transactions' "
                "AND column_name = 'needs_categorization'",
                (schema,),
            )
            assert cursor.fetchone() is None
    finally:
        connection.close()


def test_migration_004_rejects_conflicting_preexisting_rules_table(migration_004_schema):
    schema = migration_004_schema
    _apply_prerequisites(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """CREATE TABLE user_merchant_rules (
                       id BIGSERIAL PRIMARY KEY,
                       user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                       normalized_merchant TEXT NOT NULL,
                       display_merchant TEXT NOT NULL,
                       category TEXT NOT NULL,
                       created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                   )"""
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_004.MigrationError, match="ON DELETE CASCADE"):
        _apply(migration_004, schema)
