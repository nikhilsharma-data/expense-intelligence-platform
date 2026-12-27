"""Mocked tests for the additive account-currency database migration."""

import importlib
from unittest.mock import MagicMock

import psycopg2
import pytest


migration = importlib.import_module("scripts.migrations.003_account_currency")


SUPPORTED_CHECK = (
    "CHECK (((account_currency IS NULL) OR (account_currency = 'INR'::text)))"
)


def _migration_connection(
    *,
    currency_column=None,
    constraints=(),
    unsupported=0,
    ownership_fk=True,
    token_version_column=("integer", "NO"),
):
    connection = MagicMock()
    connection.closed = 0
    connection.get_transaction_status.return_value = (
        psycopg2.extensions.TRANSACTION_STATUS_IDLE
    )
    connection.__enter__.return_value = connection
    cursor = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    columns = [
        ("users", "id", "integer", "NO"),
        ("users", "role", "text", "NO"),
        ("users", "is_active", "boolean", "NO"),
        ("transactions", "user_id", "integer", "NO"),
        ("transactions", "category", "text", "YES"),
    ]
    if token_version_column:
        columns.append(("users", "token_version", *token_version_column))
    if currency_column:
        columns.append(("users", "account_currency", *currency_column))
    cursor.fetchall.side_effect = [
        [("users",), ("transactions",)],
        columns,
        list(constraints),
    ]
    cursor.fetchone.side_effect = [(ownership_fk,), (unsupported,)]
    return connection, cursor


def test_migration_preserves_unknown_currency_and_defaults_new_accounts_to_inr():
    connection, cursor = _migration_connection()

    migration.apply_migration(connection, "demo_schema")

    executed = "\n".join(str(call.args[0]) for call in cursor.execute.call_args_list)
    assert "ADD COLUMN IF NOT EXISTS" in executed
    assert "account_currency TEXT NULL" in executed
    assert "SET DEFAULT 'INR'" in executed
    assert "UPDATE" not in executed
    assert "DELETE" not in executed
    assert connection.__exit__.call_args.args == (None, None, None)


def test_migration_rerun_does_not_add_column_or_constraint_again():
    connection, cursor = _migration_connection(
        currency_column=("text", "YES"),
        constraints=[("users_account_currency_supported_check", SUPPORTED_CHECK, True)],
    )

    migration.apply_migration(connection, "demo_schema")

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert sum("ADD COLUMN IF NOT EXISTS" in statement for statement in statements) == 1
    assert not any("ADD CONSTRAINT" in statement for statement in statements)
    assert not any("VALIDATE CONSTRAINT" in statement for statement in statements)
    assert any("SET DEFAULT 'INR'" in statement for statement in statements)


def test_migration_validates_existing_unvalidated_currency_constraint():
    connection, cursor = _migration_connection(
        currency_column=("text", "YES"),
        constraints=[(
            "users_account_currency_supported_check",
            f"{SUPPORTED_CHECK} NOT VALID",
            False,
        )],
    )

    migration.apply_migration(connection, "demo_schema")

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert not any("ADD CONSTRAINT" in statement for statement in statements)
    assert any("VALIDATE CONSTRAINT" in statement for statement in statements)


@pytest.mark.parametrize(
    "definition",
    [
        SUPPORTED_CHECK,
        f"{SUPPORTED_CHECK} NOT VALID",
        "CHECK (account_currency IS NULL OR account_currency = 'INR') NOT VALID",
        "CHECK (((account_currency = 'INR'::text) OR (account_currency IS NULL))) NOT VALID",
        "CHECK ((\"account_currency\" IS NULL) OR (\"account_currency\" = 'INR'::text)) not valid",
        "CHECK((account_currency IS NULL)OR(account_currency='INR'))",
    ],
)
def test_equivalent_currency_check_accepts_canonical_and_not_valid_forms(definition):
    assert migration._equivalent_currency_check(definition) is True


@pytest.mark.parametrize(
    "definition",
    [
        "CHECK (account_currency <> 'USD')",
        "CHECK (account_currency <> 'USD') NOT VALID",
        "CHECK (account_currency = 'INR')",
        "CHECK (account_currency IS NULL OR account_currency = 'inr')",
        "CHECK (account_currency IS NULL OR account_currency = 'I N R')",
        "CHECK (account_currency IS NULL OR account_currency IN ('INR', 'USD'))",
        "CHECK (account_currency IS NULL OR account_currency = 'INR') NOT VALID NOT VALID",
        "CHECK (account_currency IS NULL OR account_currency = 'INR') NO INHERIT",
        "CHECK (((account_currency IS NULL) OR (account_currency = 'INR'::text))",
        'CHECK ("Account_Currency" IS NULL OR "Account_Currency" = \'INR\')',
    ],
)
def test_equivalent_currency_check_rejects_conflicting_or_malformed_forms(definition):
    assert migration._equivalent_currency_check(definition) is False


def test_migration_rejects_incompatible_existing_currency_column_and_rolls_back():
    connection, _cursor = _migration_connection(currency_column=("character varying", "YES"))

    with pytest.raises(migration.MigrationError, match="nullable TEXT"):
        migration.apply_migration(connection, "demo_schema")

    assert connection.__exit__.call_args.args[0] is migration.MigrationError


def test_migration_requires_ownership_migration_before_currency_migration():
    connection, cursor = _migration_connection(ownership_fk=False)

    with pytest.raises(migration.MigrationError, match="apply migration 001 first"):
        migration.apply_migration(connection, "demo_schema")

    executed = "\n".join(str(call.args[0]) for call in cursor.execute.call_args_list)
    assert "ALTER TABLE" not in executed
    assert connection.__exit__.call_args.args[0] is migration.MigrationError


def test_migration_requires_token_version_prerequisite():
    connection, cursor = _migration_connection(token_version_column=("integer", "YES"))

    with pytest.raises(migration.MigrationError, match="token_version"):
        migration.apply_migration(connection, "demo_schema")

    executed = "\n".join(str(call.args[0]) for call in cursor.execute.call_args_list)
    assert "ALTER TABLE" not in executed
    assert connection.__exit__.call_args.args[0] is migration.MigrationError


def test_migration_rejects_unsupported_currency_without_changing_existing_rows():
    connection, cursor = _migration_connection(unsupported=2)

    with pytest.raises(migration.MigrationError, match="2 unsupported account currency"):
        migration.apply_migration(connection, "demo_schema")

    executed = "\n".join(str(call.args[0]) for call in cursor.execute.call_args_list)
    assert "UPDATE" not in executed
    assert "DELETE" not in executed
    assert connection.__exit__.call_args.args[0] is migration.MigrationError


def test_migration_preserves_transaction_rows_and_rejects_conflicting_constraint():
    connection, cursor = _migration_connection(
        currency_column=("text", "YES"),
        constraints=[("unexpected_currency_check", "CHECK (account_currency <> 'USD')", True)],
    )

    with pytest.raises(migration.MigrationError, match="conflicting"):
        migration.apply_migration(connection, "demo_schema")

    executed = "\n".join(str(call.args[0]) for call in cursor.execute.call_args_list)
    assert "UPDATE" not in executed
    assert "DELETE" not in executed
    assert connection.__exit__.call_args.args[0] is migration.MigrationError


def test_migration_requires_idle_connection():
    connection = MagicMock()
    connection.closed = 0
    connection.get_transaction_status.return_value = (
        psycopg2.extensions.TRANSACTION_STATUS_INTRANS
    )

    with pytest.raises(migration.MigrationError, match="idle connection"):
        migration.apply_migration(connection, "demo_schema")
