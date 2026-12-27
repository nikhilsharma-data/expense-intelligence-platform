"""Add merchant rules and transaction categorization metadata (migration 004).

Run explicitly after base tables and migrations 001, 002, and 003 are ready:
    MIGRATION_DATABASE_URL=... python -m scripts.migrations.004_merchant_rules_and_import_metadata --schema public

This migration never loads .env or imports the application's database connector.
It does not create user_import_batches or any currency_code column, and it never
modifies users.account_currency, transaction ownership, or existing category
values. Existing rows categorized as Others, NULL, or blank are flagged with
needs_categorization = TRUE while historical categorization_source stays NULL.
"""

import argparse
import os
import re

import psycopg2
from psycopg2 import sql


SUPPORTED_CATEGORIES = (
    "Income", "Rent", "Food", "Groceries", "Transport", "Fuel",
    "Utilities", "Healthcare", "Insurance", "Investments", "Subscriptions",
    "Shopping", "EMI & Loans", "Credit Card Payment", "Cash Withdrawal",
    "Vehicle", "Transfers", "Bank Charges", "Others",
)
CATEGORIZATION_SOURCES = ("keyword_rule", "merchant_rule", "manual", "fallback")

CATEGORIZATION_SOURCE_CONSTRAINT = "transactions_categorization_source_supported_check"
MERCHANT_RULE_FK_CONSTRAINT = "fk_user_merchant_rules_user_id_users"
MERCHANT_RULE_UNIQUE_CONSTRAINT = "user_merchant_rules_user_merchant_key"
MERCHANT_RULE_NORMALIZED_CONSTRAINT = "user_merchant_rules_normalized_nonempty_check"
MERCHANT_RULE_DISPLAY_CONSTRAINT = "user_merchant_rules_display_nonempty_check"
MERCHANT_RULE_CATEGORY_CONSTRAINT = "user_merchant_rules_category_supported_check"


class MigrationError(RuntimeError):
    """Raised when the target schema or existing data cannot be migrated safely."""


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


def _compact_outside_quotes(text, column_name):
    """Compact SQL punctuation outside single-quoted literals for exact checks."""
    parts = re.split(r"('[^']*')", text)
    compacted = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            compacted.append(part)
        else:
            cleaned = re.sub(r"::text\b", "", part, flags=re.IGNORECASE)
            cleaned = re.sub(r"[\s()]", "", cleaned)
            cleaned = cleaned.replace(f'"{column_name}"', column_name)
            compacted.append(cleaned.lower())
    return "".join(compacted)


def _equivalent_role_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    literals = re.findall(r"'[^']*'", text)
    if len(literals) != 2 or set(literals) != {"'user'", "'admin'"}:
        return False
    skeleton = re.sub(r"'[^']*'", "'__L__'", _compact_outside_quotes(text, "role"))
    return skeleton in {
        "checkrole=anyarray['__L__','__L__']",
        "checkrolein'__L__','__L__'",
        "checkrole='__L__'orrole='__L__'",
    }


def _equivalent_account_currency_check(definition):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    if re.findall(r"'[^']*'", text) != ["'INR'"]:
        return False
    skeleton = re.sub(
        r"'[^']*'", "'__L__'", _compact_outside_quotes(text, "account_currency")
    )
    return skeleton in {
        "checkaccount_currencyisnulloraccount_currency='__L__'",
        "checkaccount_currency='__L__'oraccount_currencyisnull",
    }


def _equivalent_nullable_enum_check(definition, column_name, allowed_values):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    expected_literals = {f"'{value}'" for value in allowed_values}
    literals = re.findall(r"'[^']*'", text)
    if len(literals) != len(expected_literals) or set(literals) != expected_literals:
        return False
    skeleton = re.sub(r"'[^']*'", "'__L__'", _compact_outside_quotes(text, column_name))
    joined = ",".join(["'__L__'"] * len(expected_literals))
    or_terms = "or".join([f"{column_name}='__L__'"] * len(expected_literals))
    return skeleton in {
        f"check{column_name}isnullor{column_name}=anyarray[{joined}]",
        f"check{column_name}=anyarray[{joined}]or{column_name}isnull",
        f"check{column_name}isnullor{column_name}in{joined}",
        f"check{column_name}in{joined}or{column_name}isnull",
        f"check{column_name}isnullor{or_terms}",
    }


def _equivalent_enum_check(definition, column_name, allowed_values):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    expected_literals = {f"'{value}'" for value in allowed_values}
    literals = re.findall(r"'[^']*'", text)
    if len(literals) != len(expected_literals) or set(literals) != expected_literals:
        return False
    skeleton = re.sub(r"'[^']*'", "'__L__'", _compact_outside_quotes(text, column_name))
    joined = ",".join(["'__L__'"] * len(expected_literals))
    or_terms = "or".join([f"{column_name}='__L__'"] * len(expected_literals))
    return skeleton in {
        f"check{column_name}=anyarray[{joined}]",
        f"check{column_name}in{joined}",
        f"check{or_terms}",
    }


def _equivalent_nonempty_check(definition, column_name):
    text = _strip_single_not_valid(definition)
    if not _balanced_parens(text):
        return False
    if re.findall(r"'[^']*'", text) != ["''"]:
        return False
    compact = _compact_outside_quotes(text, column_name).replace("!=", "<>")
    return compact in {
        f"checkbtrim{column_name}<>''",
        f"check''<>btrim{column_name}",
    }


def _validate_prerequisites(cursor, schema):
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
        SELECT table_name, column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = %s AND (table_name, column_name) IN (
            ('users', 'id'), ('users', 'role'), ('users', 'is_active'),
            ('users', 'token_version'), ('users', 'account_currency'),
            ('transactions', 'user_id'), ('transactions', 'date'),
            ('transactions', 'category')
        )
        """,
        (schema,),
    )
    columns = {
        (row[0], row[1]): (row[2], row[3], row[4])
        for row in cursor.fetchall()
    }

    if columns.get(("users", "id"), (None,))[0] != "integer":
        raise MigrationError("users.id must be INTEGER")
    if columns.get(("transactions", "user_id"), (None, None))[:2] != ("integer", "NO"):
        raise MigrationError(
            "transactions.user_id must be non-null INTEGER; apply migration 001 first"
        )
    if ("transactions", "date") not in columns:
        raise MigrationError("transactions.date is required")
    if ("transactions", "category") not in columns:
        raise MigrationError("transactions.category is required")
    if columns.get(("users", "role"), (None, None))[:2] != ("text", "NO"):
        raise MigrationError("users.role must be non-null TEXT; apply migration 002 first")
    if columns.get(("users", "is_active"), (None, None))[:2] != ("boolean", "NO"):
        raise MigrationError(
            "users.is_active must be non-null BOOLEAN; apply migration 002 first"
        )
    if columns.get(("users", "token_version"), (None, None))[:2] != ("integer", "NO"):
        raise MigrationError(
            "users.token_version must be non-null INTEGER; apply migration 002 first"
        )

    currency_col = columns.get(("users", "account_currency"))
    currency_default = (
        re.sub(r"\s+|::text|[()']", "", str(currency_col[2]).lower())
        if currency_col and currency_col[2] is not None
        else ""
    )
    if (
        currency_col is None
        or currency_col[:2] != ("text", "YES")
        or currency_default != "inr"
    ):
        raise MigrationError(
            "users.account_currency must be nullable TEXT defaulting to INR; "
            "apply migration 003 first"
        )

    # Verify validated cascading ownership FK (migration 001).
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

    # Read-only verification of users.role and users.account_currency CHECK constraints.
    cursor.execute(
        """
        SELECT pg_get_constraintdef(c.oid), c.convalidated
        FROM pg_constraint AS c
        JOIN pg_class AS relation ON relation.oid = c.conrelid
        JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
        WHERE c.contype = 'c'
          AND namespace.nspname = %s
          AND relation.relname = 'users'
          AND (
              pg_get_constraintdef(c.oid) ILIKE %s
              OR pg_get_constraintdef(c.oid) ILIKE %s
          )
        """,
        (schema, "%role%", "%account_currency%"),
    )
    user_checks = cursor.fetchall()
    role_checks = [row for row in user_checks if "role" in str(row[0]).lower()]
    if any(not _equivalent_role_check(row[0]) for row in role_checks) or not any(
        _equivalent_role_check(row[0]) and row[1] for row in role_checks
    ):
        raise MigrationError(
            "A validated users.role check constraint is required; apply migration 002 first"
        )
    currency_checks = [
        row for row in user_checks if "account_currency" in str(row[0]).lower()
    ]
    if any(not _equivalent_account_currency_check(row[0]) for row in currency_checks) or not any(
        _equivalent_account_currency_check(row[0]) and row[1] for row in currency_checks
    ):
        raise MigrationError(
            "A validated nullable-INR users.account_currency check constraint is required; "
            "apply migration 003 first"
        )


def _ensure_check_constraint(cursor, ident, schema, table_name, needle, constraint_name, check_sql, matcher, label):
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
        (schema, table_name, f"%{needle}%"),
    )
    found = cursor.fetchall()
    if any(not matcher(row[1]) for row in found):
        raise MigrationError(f"A conflicting {label} check constraint exists")
    if not found:
        cursor.execute(
            sql.SQL("ALTER TABLE {}.{} ADD CONSTRAINT {} CHECK ({}) NOT VALID").format(
                ident,
                sql.Identifier(table_name),
                sql.Identifier(constraint_name),
                sql.SQL(check_sql),
            )
        )
        found = [(constraint_name, check_sql, False)]
    for name, _definition, validated in found:
        if not validated:
            cursor.execute(
                sql.SQL("ALTER TABLE {}.{} VALIDATE CONSTRAINT {}").format(
                    ident,
                    sql.Identifier(table_name),
                    sql.Identifier(name),
                )
            )


def apply_migration(connection, schema):
    """Apply migration 004 in one rerunnable transaction without touching account_currency."""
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
                # Lock users only against conflicting DDL (needed for the FK reference),
                # never altering users rows or users.account_currency.
                cursor.execute(
                    sql.SQL("LOCK TABLE {}.users IN SHARE ROW EXCLUSIVE MODE").format(ident)
                )
                cursor.execute(
                    sql.SQL("LOCK TABLE {}.transactions IN ACCESS EXCLUSIVE MODE").format(ident)
                )

                cursor.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = 'transactions'
                      AND column_name IN (
                          'source_transaction_id',
                          'normalized_merchant',
                          'needs_categorization',
                          'categorization_source'
                      )
                    """,
                    (schema,),
                )
                tx_columns = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
                expected_tx_columns = {
                    "source_transaction_id": ("text", "YES"),
                    "normalized_merchant": ("text", "YES"),
                    "needs_categorization": ("boolean", "NO"),
                    "categorization_source": ("text", "YES"),
                }
                for column_name, spec in expected_tx_columns.items():
                    if column_name in tx_columns and tx_columns[column_name] != spec:
                        raise MigrationError(
                            f"Existing transactions.{column_name} has an incompatible type or nullability"
                        )

                needs_column_was_missing = "needs_categorization" not in tx_columns
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.transactions "
                        "ADD COLUMN IF NOT EXISTS source_transaction_id TEXT NULL"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.transactions "
                        "ADD COLUMN IF NOT EXISTS normalized_merchant TEXT NULL"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.transactions "
                        "ADD COLUMN IF NOT EXISTS needs_categorization BOOLEAN NOT NULL DEFAULT FALSE"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.transactions "
                        "ALTER COLUMN needs_categorization SET DEFAULT FALSE"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "ALTER TABLE {}.transactions "
                        "ADD COLUMN IF NOT EXISTS categorization_source TEXT NULL"
                    ).format(ident)
                )

                if needs_column_was_missing:
                    # Flag review candidates only; never change category values or categorization_source.
                    cursor.execute(
                        sql.SQL(
                            "UPDATE {}.transactions SET needs_categorization = TRUE "
                            "WHERE category IS NULL OR btrim(category) = '' OR lower(btrim(category)) = 'others'"
                        ).format(ident)
                    )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.transactions "
                        "WHERE categorization_source IS NOT NULL "
                        "AND NOT (categorization_source = ANY (%s))"
                    ).format(ident),
                    (list(CATEGORIZATION_SOURCES),),
                )
                invalid_sources = cursor.fetchone()
                if not invalid_sources or invalid_sources[0]:
                    count = invalid_sources[0] if invalid_sources else "unknown"
                    raise MigrationError(
                        f"Found {count} unsupported transactions.categorization_source value(s); "
                        "existing transactions were not changed."
                    )

                source_literals = ", ".join(f"'{value}'" for value in CATEGORIZATION_SOURCES)
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "transactions",
                    "categorization_source",
                    CATEGORIZATION_SOURCE_CONSTRAINT,
                    f"categorization_source IS NULL OR categorization_source IN ({source_literals})",
                    lambda definition: _equivalent_nullable_enum_check(
                        definition, "categorization_source", CATEGORIZATION_SOURCES
                    ),
                    "transactions.categorization_source",
                )

                category_literals = ", ".join(f"'{value}'" for value in SUPPORTED_CATEGORIES)
                cursor.execute(
                    sql.SQL(
                        "CREATE TABLE IF NOT EXISTS {schema}.user_merchant_rules ("
                        "id BIGSERIAL PRIMARY KEY, "
                        "user_id INTEGER NOT NULL, "
                        "normalized_merchant TEXT NOT NULL, "
                        "display_merchant TEXT NOT NULL, "
                        "category TEXT NOT NULL, "
                        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                        "CONSTRAINT {fk_name} FOREIGN KEY (user_id) REFERENCES {schema}.users(id) ON DELETE CASCADE, "
                        "CONSTRAINT {unique_name} UNIQUE (user_id, normalized_merchant), "
                        "CONSTRAINT {norm_check} CHECK (btrim(normalized_merchant) <> ''), "
                        "CONSTRAINT {display_check} CHECK (btrim(display_merchant) <> ''), "
                        "CONSTRAINT {cat_check} CHECK (category IN ({categories}))"
                        ")"
                    ).format(
                        schema=ident,
                        fk_name=sql.Identifier(MERCHANT_RULE_FK_CONSTRAINT),
                        unique_name=sql.Identifier(MERCHANT_RULE_UNIQUE_CONSTRAINT),
                        norm_check=sql.Identifier(MERCHANT_RULE_NORMALIZED_CONSTRAINT),
                        display_check=sql.Identifier(MERCHANT_RULE_DISPLAY_CONSTRAINT),
                        cat_check=sql.Identifier(MERCHANT_RULE_CATEGORY_CONSTRAINT),
                        categories=sql.SQL(category_literals),
                    )
                )

                expected_rule_columns = {
                    "id": ("bigint", "NO"),
                    "user_id": ("integer", "NO"),
                    "normalized_merchant": ("text", "NO"),
                    "display_merchant": ("text", "NO"),
                    "category": ("text", "NO"),
                    "created_at": ("timestamp with time zone", "NO"),
                }
                cursor.execute(
                    """
                    SELECT column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = 'user_merchant_rules'
                    """,
                    (schema,),
                )
                found_rule_columns = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
                if any(
                    found_rule_columns.get(name) != spec
                    for name, spec in expected_rule_columns.items()
                ):
                    raise MigrationError(
                        "Existing user_merchant_rules table has an incompatible definition"
                    )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.user_merchant_rules "
                        "WHERE NOT (category = ANY (%s))"
                    ).format(ident),
                    (list(SUPPORTED_CATEGORIES),),
                )
                bad_categories = cursor.fetchone()
                if not bad_categories or bad_categories[0]:
                    count = bad_categories[0] if bad_categories else "unknown"
                    raise MigrationError(
                        f"Found {count} unsupported user_merchant_rules.category value(s); "
                        "no rules were changed."
                    )

                cursor.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {}.user_merchant_rules "
                        "WHERE btrim(normalized_merchant) = '' OR btrim(display_merchant) = ''"
                    ).format(ident)
                )
                blank_merchants = cursor.fetchone()
                if not blank_merchants or blank_merchants[0]:
                    count = blank_merchants[0] if blank_merchants else "unknown"
                    raise MigrationError(
                        f"Found {count} blank merchant rule value(s); no rules were changed."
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
                      AND relation.relname = 'user_merchant_rules'
                    """,
                    (schema,),
                )
                rule_constraints = cursor.fetchall()
                for kind, delete_action, validated, local_cols, ref_cols, ref_table, ref_schema in rule_constraints:
                    if kind == "f" and local_cols == ["user_id"]:
                        if (
                            ref_table != "users"
                            or ref_schema != schema
                            or ref_cols != ["id"]
                            or delete_action != "c"
                            or not validated
                        ):
                            raise MigrationError(
                                "user_merchant_rules.user_id must reference users.id with ON DELETE CASCADE"
                            )
                if not any(
                    row[0] == "u" and row[3] == ["normalized_merchant", "user_id"] and row[2]
                    for row in rule_constraints
                ):
                    raise MigrationError(
                        "user_merchant_rules must have a validated UNIQUE (user_id, normalized_merchant) constraint"
                    )
                if not any(
                    row[0] == "f"
                    and row[3] == ["user_id"]
                    and row[4] == ["id"]
                    and row[5] == "users"
                    and row[6] == schema
                    and row[1] == "c"
                    and row[2]
                    for row in rule_constraints
                ):
                    raise MigrationError(
                        "user_merchant_rules.user_id must have a validated cascading reference to users.id"
                    )

                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "user_merchant_rules",
                    "normalized_merchant",
                    MERCHANT_RULE_NORMALIZED_CONSTRAINT,
                    "btrim(normalized_merchant) <> ''",
                    lambda definition: _equivalent_nonempty_check(
                        definition, "normalized_merchant"
                    ),
                    "user_merchant_rules.normalized_merchant",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "user_merchant_rules",
                    "display_merchant",
                    MERCHANT_RULE_DISPLAY_CONSTRAINT,
                    "btrim(display_merchant) <> ''",
                    lambda definition: _equivalent_nonempty_check(
                        definition, "display_merchant"
                    ),
                    "user_merchant_rules.display_merchant",
                )
                _ensure_check_constraint(
                    cursor,
                    ident,
                    schema,
                    "user_merchant_rules",
                    "category",
                    MERCHANT_RULE_CATEGORY_CONSTRAINT,
                    f"category IN ({category_literals})",
                    lambda definition: _equivalent_enum_check(
                        definition, "category", SUPPORTED_CATEGORIES
                    ),
                    "user_merchant_rules.category",
                )

                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS idx_transactions_user_date "
                        "ON {}.transactions(user_id, date)"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS idx_transactions_user_source_ref "
                        "ON {}.transactions(user_id, source_transaction_id) "
                        "WHERE source_transaction_id IS NOT NULL"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS idx_transactions_user_needs_cat "
                        "ON {}.transactions(user_id) "
                        "WHERE needs_categorization IS TRUE"
                    ).format(ident)
                )
                cursor.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS idx_user_merchant_rules_user "
                        "ON {}.user_merchant_rules(user_id)"
                    ).format(ident)
                )
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(
            f"Merchant-rules migration failed and was rolled back: {exc}"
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
    print(f"Merchant-rules migration applied to schema {args.schema!r}.")


if __name__ == "__main__":
    main()
