"""Add user-scoped statement coverage intervals (migration 005).

Run explicitly after base tables and migrations 001, 002, 003, and 004 are ready:
    MIGRATION_DATABASE_URL=... python -m scripts.migrations.005_statement_coverage --schema public

This migration never loads .env or imports the application's database connector.
It does not create user_import_batches or any currency_code column, and it never
modifies users.account_currency, transaction ownership, existing transactions,
or user_merchant_rules. It never infers coverage from existing transaction dates.
"""

import argparse
import importlib
import os
import re

import psycopg2
from psycopg2 import sql


_migration_004 = importlib.import_module("scripts.migrations.004_merchant_rules_and_import_metadata")

SUPPORTED_COVERAGE_SOURCES = ("extracted_metadata", "user_confirmed")

STATEMENT_COVERAGE_FK_CONSTRAINT = "fk_user_statement_coverage_user_id_users"
STATEMENT_COVERAGE_ORDER_CONSTRAINT = "user_statement_coverage_period_order_check"
STATEMENT_COVERAGE_SOURCE_CONSTRAINT = "user_statement_coverage_source_supported_check"


class MigrationError(RuntimeError):
    """Raised when the target schema or existing data cannot be migrated safely."""


def _strip_single_not_valid(definition):
    return _migration_004._strip_single_not_valid(definition)


def _balanced_parens(text):
    return _migration_004._balanced_parens(text)


def _compact_outside_quotes(text, column_names):
    parts = re.split(r"('[^']*')", text)
    compacted = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            compacted.append(part)
        else:
            cleaned = re.sub(r"::text\b", "", part, flags=re.IGNORECASE)
            cleaned = re.sub(r"[\s()]", "", cleaned)
            for name in column_names:
                cleaned = cleaned.replace(f'"{name}"', name)
            compacted.append(cleaned.lower())
    return "".join(compacted)


def _equivalent_period_order_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    if re.findall(r"'[^']*'", text):
        return False
    compact = _compact_outside_quotes(text, ("period_start", "period_end"))
    return compact in {
        "checkperiod_end>=period_start",
        "checkperiod_start<=period_end",
    }


def _equivalent_coverage_source_check(definition):
    return _migration_004._equivalent_enum_check(
        definition, "source", SUPPORTED_COVERAGE_SOURCES
    )


def _validate_prerequisites(cursor, schema):
    try:
        _migration_004._validate_prerequisites(cursor, schema)
    except _migration_004.MigrationError as exc:
        raise MigrationError(str(exc)) from exc

    # Verify migration 004 columns on transactions.
    cursor.execute(
        """
        SELECT column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = %s
          AND table_name = 'transactions'
          AND column_name IN (
              'source_transaction_id',
              'normalized_merchant',
              'needs_categorization',
              'categorization_source'
          )
        """,
        (schema,),
    )
    tx_columns = {row[0]: (row[1], row[2], row[3]) for row in cursor.fetchall()}
    expected_tx = {
        "source_transaction_id": ("text", "YES"),
        "normalized_merchant": ("text", "YES"),
        "needs_categorization": ("boolean", "NO"),
        "categorization_source": ("text", "YES"),
    }
    if any(
        name not in tx_columns or tx_columns[name][:2] != spec
        for name, spec in expected_tx.items()
    ):
        raise MigrationError(
            "transactions categorization metadata columns are missing or incompatible; "
            "apply migration 004 first"
        )
    needs_default = str(tx_columns["needs_categorization"][2] or "").strip().lower()
    if needs_default not in {"false", "false::boolean"}:
        raise MigrationError(
            "transactions.needs_categorization must default to FALSE; apply migration 004 first"
        )

    # Verify migration 004 user_merchant_rules table exists.
    cursor.execute(
        """
        SELECT relation.relname
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = %s
          AND relation.relname = 'user_merchant_rules'
          AND relation.relkind = 'r'
        """,
        (schema,),
    )
    if not cursor.fetchone():
        raise MigrationError(
            "user_merchant_rules table is required; apply migration 004 first"
        )

    # Read-only check of validated transactions.categorization_source constraint.
    cursor.execute(
        """
        SELECT pg_get_constraintdef(c.oid), c.convalidated
        FROM pg_constraint AS c
        JOIN pg_class AS relation ON relation.oid = c.conrelid
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE c.contype = 'c'
          AND namespace.nspname = %s
          AND relation.relname = 'transactions'
          AND pg_get_constraintdef(c.oid) ILIKE %s
        """,
        (schema, "%categorization_source%"),
    )
    source_checks = cursor.fetchall()
    if any(
        not _migration_004._equivalent_nullable_enum_check(
            row[0], "categorization_source", _migration_004.CATEGORIZATION_SOURCES
        )
        for row in source_checks
    ) or not any(
        _migration_004._equivalent_nullable_enum_check(
            row[0], "categorization_source", _migration_004.CATEGORIZATION_SOURCES
        )
        and row[1]
        for row in source_checks
    ):
        raise MigrationError(
            "A validated transactions.categorization_source check constraint is required; "
            "apply migration 004 first"
        )


def _ensure_check_constraint(cursor, ident, schema, table_name, needle, constraint_name, check_sql, matcher, label):
    try:
        _migration_004._ensure_check_constraint(
            cursor, ident, schema, table_name, needle, constraint_name, check_sql, matcher, label
        )
    except _migration_004.MigrationError as exc:
        raise MigrationError(str(exc)) from exc


def apply_migration(connection, schema):
    """Apply migration 005 in one rerunnable transaction without inferring coverage."""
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
                _validate_prerequisites(cursor, schema)
                # Lock users only against conflicting DDL (needed for the FK reference).
                cursor.execute(
                    sql.SQL("LOCK TABLE {}.users IN SHARE ROW EXCLUSIVE MODE").format(ident)
                )

                source_literals = ", ".join(
                    f"'{value}'" for value in SUPPORTED_COVERAGE_SOURCES
                )
                cursor.execute(
                    sql.SQL(
                        "CREATE TABLE IF NOT EXISTS {schema}.user_statement_coverage ("
                        "id BIGSERIAL PRIMARY KEY, "
                        "user_id INTEGER NOT NULL, "
                        "period_start DATE NOT NULL, "
                        "period_end DATE NOT NULL, "
                        "source TEXT NOT NULL, "
                        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                        "CONSTRAINT {fk_name} FOREIGN KEY (user_id) "
                        "REFERENCES {schema}.users(id) ON DELETE CASCADE, "
                        "CONSTRAINT {order_check} CHECK (period_end >= period_start), "
                        "CONSTRAINT {source_check} CHECK (source IN ({sources}))"
                        ")"
                    ).format(
                        schema=ident,
                        fk_name=sql.Identifier(STATEMENT_COVERAGE_FK_CONSTRAINT),
                        order_check=sql.Identifier(STATEMENT_COVERAGE_ORDER_CONSTRAINT),
                        source_check=sql.Identifier(STATEMENT_COVERAGE_SOURCE_CONSTRAINT),
                        sources=sql.SQL(source_literals),
                    )
                )

                expected_columns = {
                    "id": ("bigint", "NO"),
                    "user_id": ("integer", "NO"),
                    "period_start": ("date", "NO"),
                    "period_end": ("date", "NO"),
                    "source": ("text", "NO"),
                    "created_at": ("timestamp with time zone", "NO"),
                }
                cursor.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = 'user_statement_coverage'
                    """,
                    (schema,),
                )
                found_columns = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
                if any(
                    found_columns.get(name) != spec
                    for name, spec in expected_columns.items()
                ):
                    raise MigrationError(
                        "Existing user_statement_coverage table has an incompatible definition"
                    )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.user_statement_coverage "
                        "WHERE period_end < period_start"
                    ).format(ident)
                )
                invalid_periods = cursor.fetchone()
                if not invalid_periods or invalid_periods[0]:
                    count = invalid_periods[0] if invalid_periods else "unknown"
                    raise MigrationError(
                        f"Found {count} user_statement_coverage row(s) with period_end < period_start; "
                        "no coverage rows were changed."
                    )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.user_statement_coverage "
                        "WHERE NOT (source = ANY (%s))"
                    ).format(ident),
                    (list(SUPPORTED_COVERAGE_SOURCES),),
                )
                invalid_sources = cursor.fetchone()
                if not invalid_sources or invalid_sources[0]:
                    count = invalid_sources[0] if invalid_sources else "unknown"
                    raise MigrationError(
                        f"Found {count} unsupported user_statement_coverage.source value(s); "
                        "no coverage rows were changed."
                    )

                cursor.execute(
                    """
                    SELECT c.contype, c.confdeltype, c.convalidated,
                           ARRAY(SELECT attribute.attname
                                 FROM unnest(c.conkey) AS key(attnum)
                                 JOIN pg_attribute AS attribute
                                   ON attribute.attrelid = c.conrelid
                                  AND attribute.attnum = key.attnum
                                 ORDER BY attribute.attname),
                           ARRAY(SELECT attribute.attname
                                 FROM unnest(c.confkey) AS key(attnum)
                                 JOIN pg_attribute AS attribute
                                   ON attribute.attrelid = c.confrelid
                                  AND attribute.attnum = key.attnum
                                 ORDER BY attribute.attname),
                           referenced.relname,
                           referenced_namespace.nspname
                    FROM pg_constraint AS c
                    JOIN pg_class AS relation ON relation.oid = c.conrelid
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    LEFT JOIN pg_class AS referenced ON referenced.oid = c.confrelid
                    LEFT JOIN pg_namespace AS referenced_namespace ON referenced_namespace.oid = referenced.relnamespace
                    WHERE namespace.nspname = %s
                      AND relation.relname = 'user_statement_coverage'
                    """,
                    (schema,),
                )
                coverage_constraints = cursor.fetchall()
                for kind, delete_action, validated, local_cols, ref_cols, ref_table, ref_schema in coverage_constraints:
                    if kind == "f" and local_cols == ["user_id"]:
                        if (
                            ref_table != "users"
                            or ref_schema != schema
                            or ref_cols != ["id"]
                            or delete_action != "c"
                            or not validated
                        ):
                            raise MigrationError(
                                "user_statement_coverage.user_id must reference users.id with ON DELETE CASCADE"
                            )
                if not any(
                    row[0] == "f"
                    and row[3] == ["user_id"]
                    and row[4] == ["id"]
                    and row[5] == "users"
                    and row[6] == schema
                    and row[1] == "c"
                    and row[2]
                    for row in coverage_constraints
                ):
                    raise MigrationError(
                        "user_statement_coverage.user_id must have a validated cascading reference to users.id"
                    )

                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "user_statement_coverage",
                    "period_end",
                    STATEMENT_COVERAGE_ORDER_CONSTRAINT,
                    "period_end >= period_start",
                    _equivalent_period_order_check,
                    "user_statement_coverage.period_end",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "user_statement_coverage",
                    "source",
                    STATEMENT_COVERAGE_SOURCE_CONSTRAINT,
                    f"source IN ({source_literals})",
                    _equivalent_coverage_source_check,
                    "user_statement_coverage.source",
                )

                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS idx_user_statement_coverage_user_period "
                        "ON {}.user_statement_coverage(user_id, period_start, period_end)"
                    ).format(ident)
                )
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            f"Statement-coverage migration failed and was rolled back: {exc}"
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
    print(f"Statement-coverage migration applied to schema {args.schema!r}.")


if __name__ == "__main__":
    main()
