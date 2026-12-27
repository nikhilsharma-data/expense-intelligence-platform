"""Add nullable account currency while defaulting new accounts to INR.

Run explicitly after the base tables and migrations 001 and 002 are ready:
    python -m scripts.migrations.003_account_currency --schema public

The caller must set MIGRATION_DATABASE_URL explicitly. This migration never
loads .env or imports the application's database connector. It preserves NULL
currency for existing users and does not modify transaction rows. It takes an
ACCESS EXCLUSIVE lock on users while changing and validating its currency
column; run it during a low-traffic maintenance window.
"""

import argparse
import os
import re

import psycopg2
from psycopg2 import sql


CONSTRAINT_NAME = "users_account_currency_supported_check"


class MigrationError(RuntimeError):
    """Raised when the existing schema or currency data is incompatible."""


def _equivalent_currency_check(definition):
    text = str(definition).strip()
    # PostgreSQL's pg_get_constraintdef() appends a single trailing NOT VALID
    # for unvalidated CHECK constraints; accept that suffix so existing
    # equivalent constraints can be validated in place.
    text = re.sub(r"\s+NOT\s+VALID$", "", text, flags=re.IGNORECASE)
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    if depth != 0:
        return False
    # Preserve exact uppercase 'INR' literal (PostgreSQL text equality is case-sensitive).
    if re.findall(r"'[^']*'", text) != ["'INR'"]:
        return False
    compact = re.sub(r"\s+|::text\b", "", text, flags=re.IGNORECASE)
    compact = re.sub(r"[()]", "", compact)
    compact = compact.replace('"account_currency"', "account_currency")
    return compact.lower() in {
        "checkaccount_currencyisnulloraccount_currency='inr'",
        "checkaccount_currency='inr'oraccount_currencyisnull",
    }


def apply_migration(connection, schema):
    """Add and validate account currency in one rerunnable transaction."""
    if not isinstance(schema, str) or not schema or "\x00" in schema:
        raise MigrationError("An explicit, non-empty PostgreSQL schema is required")
    if connection.closed:
        raise MigrationError("An open, idle database connection is required")
    if connection.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
        raise MigrationError("The migration requires an idle connection")

    ident = sql.Identifier(schema)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT relation.relname
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = %s
                      AND relation.relname IN ('users', 'transactions')
                      AND relation.relkind = 'r'
                    """,
                    (schema,),
                )
                tables = {row[0] for row in cursor.fetchall()}
                if tables != {"users", "transactions"}:
                    raise MigrationError(
                        f"Schema {schema!r} must contain users and transactions tables"
                    )

                cursor.execute(
                    """
                    SELECT table_name, column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND (table_name, column_name) IN (
                      ('users', 'id'), ('users', 'role'), ('users', 'is_active'),
                      ('users', 'token_version'), ('users', 'account_currency'),
                      ('transactions', 'user_id'), ('transactions', 'category')
                    )
                    """,
                    (schema,),
                )
                columns = {
                    (row[0], row[1]): (row[2], row[3])
                    for row in cursor.fetchall()
                }
                if columns.get(("users", "id"), (None,))[0] != "integer":
                    raise MigrationError("users.id must be INTEGER")
                if columns.get(("transactions", "user_id")) != ("integer", "NO"):
                    raise MigrationError(
                        "transactions.user_id must be non-null INTEGER; apply migration 001 first"
                    )
                if ("transactions", "category") not in columns:
                    raise MigrationError("transactions.category is required")
                if columns.get(("users", "role")) != ("text", "NO"):
                    raise MigrationError("users.role must be non-null TEXT; apply migration 002 first")
                if columns.get(("users", "is_active")) != ("boolean", "NO"):
                    raise MigrationError(
                        "users.is_active must be non-null BOOLEAN; apply migration 002 first"
                    )
                if columns.get(("users", "token_version")) != ("integer", "NO"):
                    raise MigrationError(
                        "users.token_version must be non-null INTEGER; apply migration 002 first"
                    )

                cursor.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_constraint AS ownership_fk
                        JOIN pg_class AS transaction_table
                          ON transaction_table.oid = ownership_fk.conrelid
                        JOIN pg_namespace AS transaction_schema
                          ON transaction_schema.oid = transaction_table.relnamespace
                        JOIN pg_class AS user_table
                          ON user_table.oid = ownership_fk.confrelid
                        JOIN pg_namespace AS user_schema
                          ON user_schema.oid = user_table.relnamespace
                        JOIN pg_attribute AS transaction_user_id
                          ON transaction_user_id.attrelid = transaction_table.oid
                         AND transaction_user_id.attname = 'user_id'
                         AND transaction_user_id.attnum = ANY(ownership_fk.conkey)
                        JOIN pg_attribute AS user_id
                          ON user_id.attrelid = user_table.oid
                         AND user_id.attname = 'id'
                         AND user_id.attnum = ANY(ownership_fk.confkey)
                        WHERE ownership_fk.contype = 'f'
                          AND ownership_fk.convalidated
                          AND ownership_fk.confdeltype = 'c'
                          AND ownership_fk.conkey = ARRAY[transaction_user_id.attnum]::smallint[]
                          AND ownership_fk.confkey = ARRAY[user_id.attnum]::smallint[]
                          AND transaction_schema.nspname = %s
                          AND transaction_table.relname = 'transactions'
                          AND user_schema.nspname = %s
                          AND user_table.relname = 'users'
                    )
                    """,
                    (schema, schema),
                )
                ownership_fk = cursor.fetchone()
                if not ownership_fk or not ownership_fk[0]:
                    raise MigrationError(
                        "A validated users.id ON DELETE CASCADE ownership foreign key is required; "
                        "apply migration 001 first"
                    )

                currency_column = columns.get(("users", "account_currency"))
                if currency_column and currency_column != ("text", "YES"):
                    raise MigrationError("users.account_currency must be nullable TEXT")

                # Lock only the table whose schema is being changed. Transaction
                # history is read for compatibility checks and never rewritten.
                cursor.execute(
                    sql.SQL("LOCK TABLE {}.users IN ACCESS EXCLUSIVE MODE").format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.users ADD COLUMN IF NOT EXISTS "
                        "account_currency TEXT NULL"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.users ALTER COLUMN account_currency "
                        "SET DEFAULT 'INR'"
                    ).format(ident)
                )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.users "
                        "WHERE account_currency IS NOT NULL AND account_currency <> %s"
                    ).format(ident),
                    ("INR",),
                )
                unsupported_count = cursor.fetchone()
                if not unsupported_count or unsupported_count[0]:
                    count = unsupported_count[0] if unsupported_count else "unknown"
                    raise MigrationError(
                        f"Found {count} unsupported account currency value(s); "
                        "existing users were not changed."
                    )

                cursor.execute(
                    """
                    SELECT currency_constraint.conname,
                           pg_get_constraintdef(currency_constraint.oid),
                           currency_constraint.convalidated
                    FROM pg_constraint AS currency_constraint
                    JOIN pg_class AS user_table
                      ON user_table.oid = currency_constraint.conrelid
                    JOIN pg_namespace AS user_schema
                      ON user_schema.oid = user_table.relnamespace
                    WHERE currency_constraint.contype = 'c'
                      AND user_schema.nspname = %s
                      AND user_table.relname = 'users'
                      AND pg_get_constraintdef(currency_constraint.oid) ILIKE %s
                    """,
                    (schema, "%account_currency%"),
                )
                constraints = cursor.fetchall()
                if any(not _equivalent_currency_check(row[1]) for row in constraints):
                    raise MigrationError(
                        "A conflicting users.account_currency check constraint exists"
                    )

                if not constraints:
                    cursor.execute(
                        sql.SQL(
                            "ALTER TABLE {}.users ADD CONSTRAINT {} "
                            "CHECK (account_currency IS NULL OR account_currency = 'INR') NOT VALID"
                        ).format(ident, sql.Identifier(CONSTRAINT_NAME))
                    )
                    constraints = [
                        (
                            CONSTRAINT_NAME,
                            "CHECK ((account_currency IS NULL) OR (account_currency = 'INR'))",
                            False,
                        )
                    ]
                for name, definition, validated in constraints:
                    if not validated:
                        cursor.execute(
                            sql.SQL("ALTER TABLE {}.users VALIDATE CONSTRAINT {}").format(
                                ident, sql.Identifier(name)
                            )
                        )
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            f"Account-currency migration failed and was rolled back: {exc}"
        ) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True, help="Exact PostgreSQL schema to migrate")
    args = parser.parse_args(argv)
    dsn = os.environ.get("MIGRATION_DATABASE_URL")
    if not dsn:
        parser.error("MIGRATION_DATABASE_URL must be explicitly configured")

    connection = psycopg2.connect(dsn)
    try:
        apply_migration(connection, args.schema)
    finally:
        connection.close()
    print(f"Account-currency migration applied to schema {args.schema!r}.")


if __name__ == "__main__":
    main()
