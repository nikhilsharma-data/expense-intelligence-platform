"""Add durable PostgreSQL login and account-deletion rate-limit state (migration 006).

Run explicitly after base tables and migrations 001 through 005 are ready:
    MIGRATION_DATABASE_URL=... python -m scripts.migrations.006_login_rate_limits --schema public

This module never loads .env or imports the application's database connector.
It never modifies users, transactions, user_merchant_rules, or
user_statement_coverage, and stores only HMAC-SHA256 bucket digests rather than
raw emails, passwords, IP addresses, or JWTs.
"""

import argparse
import importlib
import os
import re

import psycopg2
from psycopg2 import sql


_migration_005 = importlib.import_module("scripts.migrations.005_statement_coverage")

SUPPORTED_BUCKET_TYPES = ("login_ip_email", "login_ip", "delete_account_user")

RATE_LIMIT_KEY_HEX_CONSTRAINT = "login_rate_limits_bucket_key_hex_check"
RATE_LIMIT_BUCKET_TYPE_CONSTRAINT = "login_rate_limits_bucket_type_check"
RATE_LIMIT_FAILED_COUNT_CONSTRAINT = "login_rate_limits_failed_count_check"
RATE_LIMIT_LOCK_ORDER_CONSTRAINT = "login_rate_limits_lock_after_window_check"
RATE_LIMIT_CLEANUP_INDEX = "idx_login_rate_limits_cleanup"


class MigrationError(RuntimeError):
    """Raised when the target schema or existing objects cannot be migrated safely."""


def _strip_single_not_valid(definition):
    text = str(definition or "").strip()
    return re.sub(r"\s+NOT\s+VALID$", "", text, flags=re.IGNORECASE)


def _balanced_parens(text):
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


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


def _equivalent_bucket_key_hex_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    literals = re.findall(r"'[^']*'", text)
    if literals != ["'^[0-9a-f]{64}$'"]:
        return False
    compact = _compact_outside_quotes(text, ("bucket_key",))
    return compact == "checkbucket_key~'^[0-9a-f]{64}$'"


def _equivalent_bucket_type_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    expected = {f"'{value}'" for value in SUPPORTED_BUCKET_TYPES}
    literals = re.findall(r"'[^']*'", text)
    if len(literals) != len(expected) or set(literals) != expected:
        return False
    skeleton = re.sub(
        r"'[^']*'", "'__L__'", _compact_outside_quotes(text, ("bucket_type",))
    )
    joined = ",".join(["'__L__'"] * len(expected))
    or_terms = "or".join([f"bucket_type='__L__'"] * len(expected))
    return skeleton in {
        f"checkbucket_type=anyarray[{joined}]",
        f"checkbucket_typein{joined}",
        f"check{or_terms}",
    }


def _equivalent_failed_count_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    if re.findall(r"'[^']*'", text):
        return False
    compact = _compact_outside_quotes(text, ("failed_count",))
    return compact in {"checkfailed_count>=0", "check0<=failed_count"}


def _equivalent_lock_order_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    if re.findall(r"'[^']*'", text):
        return False
    compact = _compact_outside_quotes(text, ("locked_until", "window_started_at"))
    return compact in {
        "checklocked_untilisnullorlocked_until>=window_started_at",
        "checklocked_until>=window_started_atorlocked_untilisnull",
        "checklocked_untilisnullorwindow_started_at<=locked_until",
        "checkwindow_started_at<=locked_untilorlocked_untilisnull",
    }


def _validate_prerequisites(cursor, schema):
    try:
        _migration_005._validate_prerequisites(cursor, schema)
    except _migration_005.MigrationError as exc:
        raise MigrationError(str(exc)) from exc

    cursor.execute(
        """
        SELECT 1
        FROM pg_class AS relation
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE namespace.nspname = %s
          AND relation.relname = 'user_statement_coverage'
          AND relation.relkind = 'r'
        """,
        (schema,),
    )
    if cursor.fetchone() is None:
        raise MigrationError(
            "user_statement_coverage table is required; apply migration 005 first"
        )


def _ensure_check_constraint(
    cursor,
    ident,
    schema,
    table,
    column_marker,
    constraint_name,
    expression_sql,
    equivalence_fn,
    label,
):
    cursor.execute(
        """
        SELECT c.conname, pg_get_constraintdef(c.oid), c.convalidated
        FROM pg_constraint AS c
        JOIN pg_class AS relation ON relation.oid = c.conrelid
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE c.contype = 'c'
          AND namespace.nspname = %s
          AND relation.relname = %s
          AND pg_get_constraintdef(c.oid) ILIKE %s
        """,
        (schema, table, f"%{column_marker}%"),
    )
    constraints = cursor.fetchall()
    if any(not equivalence_fn(row[1]) for row in constraints):
        raise MigrationError(f"A conflicting {label} check constraint exists")

    if not constraints:
        cursor.execute(
            sql.SQL(
                "ALTER TABLE {}.{} ADD CONSTRAINT {} CHECK ({}) NOT VALID"
            ).format(
                ident,
                sql.Identifier(table),
                sql.Identifier(constraint_name),
                sql.SQL(expression_sql),
            )
        )
        constraints = [(constraint_name, f"CHECK ({expression_sql})", False)]

    for name, _definition, validated in constraints:
        if not validated:
            cursor.execute(
                sql.SQL("ALTER TABLE {}.{} VALIDATE CONSTRAINT {}").format(
                    ident,
                    sql.Identifier(table),
                    sql.Identifier(name),
                )
            )


def apply_migration(connection, schema):
    """Create and validate login_rate_limits idempotently in one transaction."""
    if not isinstance(schema, str) or not schema or "\x00" in schema:
        raise MigrationError("An explicit, non-empty PostgreSQL schema is required")
    if connection.closed:
        raise MigrationError("An open, idle database connection is required")
    if connection.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
        raise MigrationError("The migration requires an idle connection")

    ident = sql.Identifier(schema)
    bucket_literals = ", ".join(f"'{value}'" for value in SUPPORTED_BUCKET_TYPES)
    try:
        with connection:
            with connection.cursor() as cursor:
                _validate_prerequisites(cursor, schema)

                cursor.execute(
                    sql.SQL(
                        "CREATE TABLE IF NOT EXISTS {schema}.login_rate_limits ("
                        "bucket_key TEXT PRIMARY KEY, "
                        "bucket_type TEXT NOT NULL, "
                        "failed_count INTEGER NOT NULL, "
                        "window_started_at TIMESTAMPTZ NOT NULL, "
                        "locked_until TIMESTAMPTZ NULL, "
                        "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                        "CONSTRAINT {key_check} CHECK (bucket_key ~ '^[0-9a-f]{{64}}$'), "
                        "CONSTRAINT {type_check} CHECK (bucket_type IN ({buckets})), "
                        "CONSTRAINT {count_check} CHECK (failed_count >= 0), "
                        "CONSTRAINT {lock_check} CHECK (locked_until IS NULL OR locked_until >= window_started_at)"
                        ")"
                    ).format(
                        schema=ident,
                        key_check=sql.Identifier(RATE_LIMIT_KEY_HEX_CONSTRAINT),
                        type_check=sql.Identifier(RATE_LIMIT_BUCKET_TYPE_CONSTRAINT),
                        count_check=sql.Identifier(RATE_LIMIT_FAILED_COUNT_CONSTRAINT),
                        lock_check=sql.Identifier(RATE_LIMIT_LOCK_ORDER_CONSTRAINT),
                        buckets=sql.SQL(bucket_literals),
                    )
                )

                expected_columns = {
                    "bucket_key": ("text", "NO"),
                    "bucket_type": ("text", "NO"),
                    "failed_count": ("integer", "NO"),
                    "window_started_at": ("timestamp with time zone", "NO"),
                    "locked_until": ("timestamp with time zone", "YES"),
                    "updated_at": ("timestamp with time zone", "NO"),
                }
                cursor.execute(
                    """
                    SELECT column_name, data_type, is_nullable, column_default
                    FROM information_schema.columns
                    WHERE table_schema = %s
                      AND table_name = 'login_rate_limits'
                    """,
                    (schema,),
                )
                actual_columns = {
                    row[0]: (row[1], row[2], row[3]) for row in cursor.fetchall()
                }
                for col_name, (expected_type, expected_null) in expected_columns.items():
                    if col_name not in actual_columns or actual_columns[col_name][:2] != (
                        expected_type,
                        expected_null,
                    ):
                        raise MigrationError(
                            f"login_rate_limits.{col_name} must be {expected_type} "
                            f"(nullable={expected_null})"
                        )
                updated_default = re.sub(
                    r"\s+", "", str(actual_columns["updated_at"][2] or "").lower()
                )
                if updated_default not in {"now()", "current_timestamp"}:
                    raise MigrationError(
                        "login_rate_limits.updated_at must default to NOW()"
                    )

                cursor.execute(
                    """
                    SELECT array_agg(attribute.attname::text ORDER BY key.ordinality)
                    FROM pg_constraint AS c
                    JOIN pg_class AS relation ON relation.oid = c.conrelid
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS key(attnum, ordinality) ON TRUE
                    JOIN pg_attribute AS attribute
                      ON attribute.attrelid = relation.oid
                     AND attribute.attnum = key.attnum
                    WHERE c.contype = 'p'
                      AND namespace.nspname = %s
                      AND relation.relname = 'login_rate_limits'
                    GROUP BY c.oid
                    """,
                    (schema,),
                )
                pk_row = cursor.fetchone()
                if not pk_row or pk_row[0] != ["bucket_key"]:
                    raise MigrationError(
                        "login_rate_limits must define PRIMARY KEY (bucket_key)"
                    )

                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "login_rate_limits",
                    "bucket_key",
                    RATE_LIMIT_KEY_HEX_CONSTRAINT,
                    "bucket_key ~ '^[0-9a-f]{64}$'",
                    _equivalent_bucket_key_hex_check,
                    "login_rate_limits.bucket_key",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "login_rate_limits",
                    "bucket_type",
                    RATE_LIMIT_BUCKET_TYPE_CONSTRAINT,
                    f"bucket_type IN ({bucket_literals})",
                    _equivalent_bucket_type_check,
                    "login_rate_limits.bucket_type",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "login_rate_limits",
                    "failed_count",
                    RATE_LIMIT_FAILED_COUNT_CONSTRAINT,
                    "failed_count >= 0",
                    _equivalent_failed_count_check,
                    "login_rate_limits.failed_count",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "login_rate_limits",
                    "locked_until",
                    RATE_LIMIT_LOCK_ORDER_CONSTRAINT,
                    "locked_until IS NULL OR locked_until >= window_started_at",
                    _equivalent_lock_order_check,
                    "login_rate_limits.locked_until",
                )

                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS {} "
                        "ON {}.login_rate_limits (updated_at, locked_until)"
                    ).format(sql.Identifier(RATE_LIMIT_CLEANUP_INDEX), ident)
                )

                # Verify the cleanup index covers (updated_at, locked_until) and is valid.
                cursor.execute(
                    """
                    SELECT idx.indisvalid,
                           am.amname,
                           array_agg(att.attname::text ORDER BY key.ordinality)
                    FROM pg_index AS idx
                    JOIN pg_class AS tbl ON tbl.oid = idx.indrelid
                    JOIN pg_namespace AS ns ON ns.oid = tbl.relnamespace
                    JOIN pg_class AS icls ON icls.oid = idx.indexrelid
                    JOIN pg_am AS am ON am.oid = icls.relam
                    JOIN LATERAL unnest(idx.indkey) WITH ORDINALITY AS key(attnum, ordinality) ON TRUE
                    JOIN pg_attribute AS att
                      ON att.attrelid = tbl.oid
                     AND att.attnum = key.attnum
                    WHERE ns.nspname = %s
                      AND tbl.relname = 'login_rate_limits'
                    GROUP BY idx.indexrelid, idx.indisvalid, am.amname
                    """,
                    (schema,),
                )
                indexes = cursor.fetchall()
                if not any(
                    is_valid and amname == "btree" and cols == ["updated_at", "locked_until"]
                    for is_valid, amname, cols in indexes
                ):
                    raise MigrationError(
                        "login_rate_limits requires a valid btree cleanup index on "
                        "(updated_at, locked_until)"
                    )
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            f"Rate-limit migration failed and was rolled back: {exc}"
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
    print(f"Rate-limit migration applied to schema {args.schema!r}.")


if __name__ == "__main__":
    main()
