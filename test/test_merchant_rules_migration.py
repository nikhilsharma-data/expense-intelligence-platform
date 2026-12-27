"""Mocked unit tests for migration 004 (merchant rules and categorization metadata)."""

import importlib
from unittest.mock import MagicMock

import psycopg2
import pytest


migration = importlib.import_module("scripts.migrations.004_merchant_rules_and_import_metadata")

ROLE_CHECK = "CHECK ((role = ANY (ARRAY['user'::text, 'admin'::text])))"
CURRENCY_CHECK = "CHECK (((account_currency IS NULL) OR (account_currency = 'INR'::text)))"
SOURCE_CHECK = (
    "CHECK (((categorization_source IS NULL) OR "
    "(categorization_source = ANY (ARRAY['keyword_rule'::text, 'merchant_rule'::text, "
    "'manual'::text, 'fallback'::text]))))"
)
NORMALIZED_CHECK = "CHECK ((btrim(normalized_merchant) <> ''::text))"
DISPLAY_CHECK = "CHECK ((btrim(display_merchant) <> ''::text))"
CATEGORY_CHECK = (
    "CHECK ((category = ANY (ARRAY["
    + ", ".join(f"'{cat}'::text" for cat in migration.SUPPORTED_CATEGORIES)
    + "])))"
)


def _valid_prereq_columns():
    return [
        ("users", "id", "integer", "NO", "nextval('users_id_seq'::regclass)"),
        ("users", "role", "text", "NO", "'user'::text"),
        ("users", "is_active", "boolean", "NO", "true"),
        ("users", "token_version", "integer", "NO", "0"),
        ("users", "account_currency", "text", "YES", "'INR'::text"),
        ("transactions", "user_id", "integer", "NO", None),
        ("transactions", "date", "date", "YES", None),
        ("transactions", "category", "text", "YES", None),
    ]


def _valid_rule_columns():
    return [
        ("id", "bigint", "NO"),
        ("user_id", "integer", "NO"),
        ("normalized_merchant", "text", "NO"),
        ("display_merchant", "text", "NO"),
        ("category", "text", "NO"),
        ("created_at", "timestamp with time zone", "NO"),
    ]


def _valid_rule_constraints(schema="demo_schema"):
    return [
        ("u", None, True, ["normalized_merchant", "user_id"], [], None, None),
        ("f", "c", True, ["user_id"], ["id"], "users", schema),
    ]


def _migration_connection(
    *,
    tables=None,
    prereq_columns=None,
    ownership_fk=True,
    user_checks=None,
    tx_columns=None,
    invalid_sources=0,
    source_checks=None,
    rule_columns=None,
    bad_categories=0,
    blank_merchants=0,
    rule_constraints=None,
    norm_checks=None,
    display_checks=None,
    category_checks=None,
):
    connection = MagicMock()
    connection.closed = 0
    connection.get_transaction_status.return_value = (
        psycopg2.extensions.TRANSACTION_STATUS_IDLE
    )
    connection.__enter__.return_value = connection
    cursor = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    if tables is None:
        tables = [("users",), ("transactions",)]
    if prereq_columns is None:
        prereq_columns = _valid_prereq_columns()
    if user_checks is None:
        user_checks = [(ROLE_CHECK, True), (CURRENCY_CHECK, True)]
    if tx_columns is None:
        tx_columns = []
    if source_checks is None:
        source_checks = []
    if rule_columns is None:
        rule_columns = _valid_rule_columns()
    if rule_constraints is None:
        rule_constraints = _valid_rule_constraints()
    if norm_checks is None:
        norm_checks = [(migration.MERCHANT_RULE_NORMALIZED_CONSTRAINT, NORMALIZED_CHECK, True)]
    if display_checks is None:
        display_checks = [(migration.MERCHANT_RULE_DISPLAY_CONSTRAINT, DISPLAY_CHECK, True)]
    if category_checks is None:
        category_checks = [(migration.MERCHANT_RULE_CATEGORY_CONSTRAINT, CATEGORY_CHECK, True)]

    cursor.fetchall.side_effect = [
        tables,
        prereq_columns,
        user_checks,
        tx_columns,
        source_checks,
        rule_columns,
        rule_constraints,
        norm_checks,
        display_checks,
        category_checks,
    ]
    cursor.fetchone.side_effect = [
        (ownership_fk,),
        (invalid_sources,),
        (bad_categories,),
        (blank_merchants,),
    ]
    return connection, cursor


def test_migration_004_adds_metadata_flags_review_rows_and_creates_rules_table():
    connection, cursor = _migration_connection()

    migration.apply_migration(connection, "demo_schema")

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    executed = "\n".join(statements)
    assert "ADD COLUMN IF NOT EXISTS source_transaction_id TEXT NULL" in executed
    assert "ADD COLUMN IF NOT EXISTS normalized_merchant TEXT NULL" in executed
    assert "ADD COLUMN IF NOT EXISTS needs_categorization BOOLEAN NOT NULL DEFAULT FALSE" in executed
    assert "ADD COLUMN IF NOT EXISTS categorization_source TEXT NULL" in executed
    assert "SET needs_categorization = TRUE" in executed
    assert "lower(btrim(category)) = 'others'" in executed
    assert "CREATE TABLE IF NOT EXISTS" in executed
    assert "user_merchant_rules" in executed
    assert "UNIQUE (user_id, normalized_merchant)" in executed
    assert "ON DELETE CASCADE" in executed
    assert "idx_transactions_user_date" in executed
    assert "idx_transactions_user_source_ref" in executed
    assert "idx_transactions_user_needs_cat" in executed
    assert "idx_user_merchant_rules_user" in executed
    # Explicit exclusions: no import batches, no currency_code, no users alterations.
    assert "user_import_batches" not in executed
    assert "currency_code" not in executed
    assert "ALTER TABLE" in executed
    assert not any("ALTER TABLE" in stmt and "users" in stmt for stmt in statements)
    assert not any("UPDATE" in stmt and "account_currency" in stmt for stmt in statements)
    assert not any("UPDATE" in stmt and "categorization_source" in stmt for stmt in statements)
    assert not any("SET category" in stmt for stmt in statements)
    assert not any("DELETE FROM" in stmt for stmt in statements)
    assert connection.__exit__.call_args.args == (None, None, None)


def test_migration_004_rerun_skips_historical_backfill_and_constraint_recreation():
    connection, cursor = _migration_connection(
        tx_columns=[
            ("source_transaction_id", "text", "YES"),
            ("normalized_merchant", "text", "YES"),
            ("needs_categorization", "boolean", "NO"),
            ("categorization_source", "text", "YES"),
        ],
        source_checks=[(migration.CATEGORIZATION_SOURCE_CONSTRAINT, SOURCE_CHECK, True)],
    )

    migration.apply_migration(connection, "demo_schema")

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert not any("SET needs_categorization = TRUE" in stmt for stmt in statements)
    assert not any("ADD CONSTRAINT" in stmt for stmt in statements)
    assert not any("VALIDATE CONSTRAINT" in stmt for stmt in statements)


def test_migration_004_validates_existing_unvalidated_equivalent_constraints():
    connection, cursor = _migration_connection(
        tx_columns=[
            ("source_transaction_id", "text", "YES"),
            ("normalized_merchant", "text", "YES"),
            ("needs_categorization", "boolean", "NO"),
            ("categorization_source", "text", "YES"),
        ],
        source_checks=[(migration.CATEGORIZATION_SOURCE_CONSTRAINT, f"{SOURCE_CHECK} NOT VALID", False)],
        norm_checks=[(migration.MERCHANT_RULE_NORMALIZED_CONSTRAINT, f"{NORMALIZED_CHECK} NOT VALID", False)],
        display_checks=[(migration.MERCHANT_RULE_DISPLAY_CONSTRAINT, f"{DISPLAY_CHECK} NOT VALID", False)],
        category_checks=[(migration.MERCHANT_RULE_CATEGORY_CONSTRAINT, f"{CATEGORY_CHECK} NOT VALID", False)],
    )

    migration.apply_migration(connection, "demo_schema")

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert not any("ADD CONSTRAINT" in stmt for stmt in statements)
    assert sum("VALIDATE CONSTRAINT" in stmt for stmt in statements) == 4


def test_migration_004_requires_migrations_001_002_and_003():
    # Missing 001 (nullable transactions.user_id)
    cols_001 = [
        ("transactions", "user_id", "integer", "YES", None) if row[:2] == ("transactions", "user_id") else row
        for row in _valid_prereq_columns()
    ]
    conn, cursor = _migration_connection(prereq_columns=cols_001)
    with pytest.raises(migration.MigrationError, match="apply migration 001 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)

    # Missing 001 cascading FK
    conn, cursor = _migration_connection(ownership_fk=False)
    with pytest.raises(migration.MigrationError, match="apply migration 001 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)

    # Missing 002 (missing role column)
    cols_002 = [row for row in _valid_prereq_columns() if row[:2] != ("users", "role")]
    conn, cursor = _migration_connection(prereq_columns=cols_002)
    with pytest.raises(migration.MigrationError, match="apply migration 002 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)

    # Missing 002 validated role CHECK
    conn, cursor = _migration_connection(user_checks=[(ROLE_CHECK, False), (CURRENCY_CHECK, True)])
    with pytest.raises(migration.MigrationError, match="apply migration 002 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)

    # Missing 003 (missing account_currency)
    cols_003 = [row for row in _valid_prereq_columns() if row[:2] != ("users", "account_currency")]
    conn, cursor = _migration_connection(prereq_columns=cols_003)
    with pytest.raises(migration.MigrationError, match="apply migration 003 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)

    # Missing 003 validated account_currency CHECK
    conn, cursor = _migration_connection(user_checks=[(ROLE_CHECK, True), (CURRENCY_CHECK, False)])
    with pytest.raises(migration.MigrationError, match="apply migration 003 first"):
        migration.apply_migration(conn, "demo_schema")
    assert not any("ALTER TABLE" in str(call.args[0]) for call in cursor.execute.call_args_list)


def test_migration_004_rejects_incompatible_columns_data_and_constraints():
    conn, _ = _migration_connection(tx_columns=[("needs_categorization", "text", "YES")])
    with pytest.raises(migration.MigrationError, match="incompatible type or nullability"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(invalid_sources=2)
    with pytest.raises(migration.MigrationError, match="2 unsupported transactions.categorization_source"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(source_checks=[("bad_src", "CHECK (categorization_source <> 'bad')", True)])
    with pytest.raises(migration.MigrationError, match="conflicting transactions.categorization_source"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(bad_categories=1)
    with pytest.raises(migration.MigrationError, match="1 unsupported user_merchant_rules.category"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(blank_merchants=1)
    with pytest.raises(migration.MigrationError, match="1 blank merchant rule"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(
        rule_constraints=[("f", "c", True, ["user_id"], ["id"], "users", "demo_schema")]
    )
    with pytest.raises(migration.MigrationError, match="UNIQUE"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(
        rule_constraints=[
            ("u", None, True, ["normalized_merchant", "user_id"], [], None, None),
            ("f", "a", True, ["user_id"], ["id"], "users", "demo_schema"),
        ]
    )
    with pytest.raises(migration.MigrationError, match="ON DELETE CASCADE"):
        migration.apply_migration(conn, "demo_schema")

    conn, _ = _migration_connection(
        category_checks=[("bad_cat", "CHECK (category <> 'USD')", True)]
    )
    with pytest.raises(migration.MigrationError, match="conflicting user_merchant_rules.category"):
        migration.apply_migration(conn, "demo_schema")


def test_migration_004_requires_idle_connection():
    connection = MagicMock()
    connection.closed = 0
    connection.get_transaction_status.return_value = (
        psycopg2.extensions.TRANSACTION_STATUS_INTRANS
    )

    with pytest.raises(migration.MigrationError, match="idle connection"):
        migration.apply_migration(connection, "demo_schema")


@pytest.mark.parametrize(
    "definition",
    [
        SOURCE_CHECK,
        f"{SOURCE_CHECK} NOT VALID",
        "CHECK (categorization_source IS NULL OR categorization_source IN ('fallback', 'manual', 'merchant_rule', 'keyword_rule')) NOT VALID",
    ],
)
def test_migration_004_source_check_normalization_accepts_equivalent_forms(definition):
    assert migration._equivalent_nullable_enum_check(
        definition, "categorization_source", migration.CATEGORIZATION_SOURCES
    ) is True


@pytest.mark.parametrize(
    "definition",
    [
        "CHECK (categorization_source <> 'bad')",
        "CHECK (categorization_source IN ('keyword_rule', 'merchant_rule', 'manual', 'fallback'))",
        "CHECK (categorization_source IS NULL OR categorization_source IN ('KEYWORD_RULE', 'merchant_rule', 'manual', 'fallback'))",
        f"{SOURCE_CHECK} NOT VALID NOT VALID",
        "CHECK (((categorization_source IS NULL) OR (categorization_source = 'manual'::text))",
    ],
)
def test_migration_004_source_check_normalization_rejects_invalid_forms(definition):
    assert migration._equivalent_nullable_enum_check(
        definition, "categorization_source", migration.CATEGORIZATION_SOURCES
    ) is False


def test_migration_004_category_and_nonempty_check_normalization():
    assert migration._equivalent_enum_check(
        CATEGORY_CHECK, "category", migration.SUPPORTED_CATEGORIES
    ) is True
    assert migration._equivalent_enum_check(
        f"{CATEGORY_CHECK} NOT VALID", "category", migration.SUPPORTED_CATEGORIES
    ) is True
    assert migration._equivalent_enum_check(
        CATEGORY_CHECK.replace("'Food'", "'food'"), "category", migration.SUPPORTED_CATEGORIES
    ) is False
    assert migration._equivalent_enum_check(
        CATEGORY_CHECK.replace("'EMI & Loans'::text, ", ""), "category", migration.SUPPORTED_CATEGORIES
    ) is False
    assert migration._equivalent_nonempty_check(
        f"{NORMALIZED_CHECK} NOT VALID", "normalized_merchant"
    ) is True
    assert migration._equivalent_nonempty_check(
        "CHECK (normalized_merchant <> '')", "normalized_merchant"
    ) is False
