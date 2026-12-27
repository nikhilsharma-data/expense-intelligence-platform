"""Opt-in PostgreSQL rehearsal tests for migrations 001, 002, and admin bootstrap.

All connections delegate to migration 001's existing guarded test connector.
No dotenv or application database configuration is loaded by this module.
"""

import importlib
import importlib.util
import os
import re
import uuid
from pathlib import Path

import bcrypt
import psycopg2
import pytest
from psycopg2 import sql


_guard_path = Path(__file__).with_name("test_transaction_ownership_migration.py")
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

migration_001 = _guard.migration
migration_002 = importlib.import_module("scripts.migrations.002_user_roles")
bootstrap = importlib.import_module("scripts.bootstrap_admin")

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
def legacy_schema():
    """Create only a random schema with synthetic legacy tables and data space."""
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
                "Safe migration-rehearsal cleanup aborted; no cascading cleanup was performed"
            ) from None
        finally:
            cleanup.close()


def _seed_user(schema, email="legacy@example.invalid", token_version=7):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (name, email, password_hash, token_version) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                ("Synthetic Legacy User", email, "synthetic-hash", token_version),
            )
            user_id = cursor.fetchone()[0]
        connection.commit()
        return user_id
    finally:
        connection.close()


def _seed_transaction(schema, user_id, description="legacy synthetic transaction"):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO transactions (user_id, description, amount) "
                "VALUES (%s, %s, %s) RETURNING id",
                (user_id, description, 12.5),
            )
            transaction_id = cursor.fetchone()[0]
        connection.commit()
        return transaction_id
    finally:
        connection.close()


def _apply(migration, schema):
    connection = _connect()
    try:
        migration.apply_migration(connection, schema)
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


def _user_values(schema, user_id):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT role, is_active, token_version FROM users WHERE id = %s",
                (user_id,),
            )
            return cursor.fetchone()
    finally:
        connection.close()


def _ownership_foreign_keys(schema):
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT target_ns.nspname, target.relname, con.confdeltype,
                          con.convalidated,
                          array_agg(source_column.attname ORDER BY source_key.position),
                          array_agg(target_column.attname ORDER BY target_key.position),
                          pg_get_constraintdef(con.oid)
                   FROM pg_constraint AS con
                   JOIN pg_class AS source ON source.oid = con.conrelid
                   JOIN pg_namespace AS source_ns ON source_ns.oid = source.relnamespace
                   JOIN pg_class AS target ON target.oid = con.confrelid
                   JOIN pg_namespace AS target_ns ON target_ns.oid = target.relnamespace
                   JOIN LATERAL unnest(con.conkey) WITH ORDINALITY
                        AS source_key(attnum, position) ON TRUE
                   JOIN pg_attribute AS source_column
                        ON source_column.attrelid = source.oid
                       AND source_column.attnum = source_key.attnum
                   JOIN LATERAL unnest(con.confkey) WITH ORDINALITY
                        AS target_key(attnum, position)
                        ON target_key.position = source_key.position
                   JOIN pg_attribute AS target_column
                        ON target_column.attrelid = target.oid
                       AND target_column.attnum = target_key.attnum
                   WHERE source_ns.nspname = %s AND source.relname = 'transactions'
                     AND con.contype = 'f'
                   GROUP BY con.oid, target_ns.nspname, target.relname,
                            con.confdeltype, con.convalidated""",
                (schema,),
            )
            return cursor.fetchall()
    finally:
        connection.close()


def _apply_both(schema):
    _apply(migration_001, schema)
    _apply(migration_002, schema)


def _role_checks(schema):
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
                (schema, "%role%"),
            )
            return cursor.fetchall()
    finally:
        connection.close()


def _assert_expected_role_check(rows):
    assert len(rows) == 1
    name, definition, validated = rows[0]
    normalized = re.sub(r"\s+|::text|\"", "", definition.lower())
    assert name == "users_role_allowed_check"
    assert normalized in {
        "check((role=any(array['user','admin'])))",
        "check((role=any(array['admin','user'])))",
    }
    assert validated is True


def test_legacy_schema_migrates_sequentially_and_reruns_safely(legacy_schema):
    schema = legacy_schema
    user_id = _seed_user(schema, token_version=7)
    transaction_id = _seed_transaction(schema, user_id)

    _apply_both(schema)

    assert _column_state(schema, "transactions", "user_id")[1] == "NO"
    foreign_keys = _ownership_foreign_keys(schema)
    assert len(foreign_keys) == 1
    (
        target_schema,
        target_table,
        delete_action,
        validated,
        source_columns,
        target_columns,
        definition,
    ) = foreign_keys[0]
    assert (target_schema, target_table, delete_action, validated) == (
        schema,
        "users",
        "c",
        True,
    )
    assert source_columns == ["user_id"]
    assert target_columns == ["id"]
    assert "ON DELETE CASCADE" in definition
    assert _column_state(schema, "users", "role") == ("text", "NO", "'user'::text")
    assert _column_state(schema, "users", "is_active") == ("boolean", "NO", "true")
    assert _user_values(schema, user_id) == ("user", True, 8)

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT user_id, description FROM {}.transactions WHERE id = %s").format(
                    sql.Identifier(schema)
                ),
                (transaction_id,),
            )
            assert cursor.fetchone() == (user_id, "legacy synthetic transaction")
        connection.commit()
    finally:
        connection.close()
    _assert_expected_role_check(_role_checks(schema))

    # Both legal role values are accepted by the database constraint.
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("UPDATE users SET role = 'admin' WHERE id = %s", (user_id,))
        connection.commit()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE users SET role = 'user' WHERE id = %s", (user_id,))
        connection.commit()
        with connection.cursor() as cursor:
            with pytest.raises(psycopg2.IntegrityError):
                cursor.execute("UPDATE users SET role = 'superadmin' WHERE id = %s", (user_id,))
        connection.rollback()
    finally:
        connection.close()

    _apply_both(schema)
    assert _user_values(schema, user_id) == ("user", True, 8)
    foreign_keys = _ownership_foreign_keys(schema)
    assert len(foreign_keys) == 1
    assert foreign_keys[0][4:6] == (["user_id"], ["id"])
    _assert_expected_role_check(_role_checks(schema))

    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, user_id, description, amount::text "
                "FROM transactions ORDER BY id"
            )
            assert cursor.fetchall() == [
                (transaction_id, user_id, "legacy synthetic transaction", "12.5")
            ]
            cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
            cursor.execute("SELECT count(*) FROM transactions WHERE id = %s", (transaction_id,))
            assert cursor.fetchone()[0] == 0
        connection.commit()
    finally:
        connection.close()


def test_invalid_role_migration_rolls_back_backfill_and_schema_changes(legacy_schema):
    schema = legacy_schema
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users ADD COLUMN role TEXT")
            cursor.execute("ALTER TABLE users ADD COLUMN is_active BOOLEAN")
            cursor.execute(
                "INSERT INTO users (name, email, password_hash, token_version, role, is_active) "
                "VALUES (%s, %s, %s, %s, %s, %s), (%s, %s, %s, %s, %s, %s)",
                (
                    "Synthetic invalid role", "invalid@example.invalid", "hash", 3, "blocked", True,
                    "Synthetic null role", "null@example.invalid", "hash", 6, None, None,
                ),
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_002.MigrationError, match="unsupported role value"):
        _apply(migration_002, schema)

    assert _column_state(schema, "users", "role") == ("text", "YES", None)
    assert _column_state(schema, "users", "is_active") == ("boolean", "YES", None)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT role, is_active, token_version FROM users ORDER BY id")
            assert cursor.fetchall() == [("blocked", True, 3), (None, None, 6)]
        connection.commit()
    finally:
        connection.close()


def test_conflicting_role_check_aborts_without_partial_changes(legacy_schema):
    schema = legacy_schema
    user_id = _seed_user(schema, token_version=4)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
            cursor.execute(
                "ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
            cursor.execute(
                "ALTER TABLE users ADD CONSTRAINT users_role_conflict_check "
                "CHECK (role <> 'blocked')"
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_002.MigrationError, match="Conflicting CHECK constraint"):
        _apply(migration_002, schema)

    assert _column_state(schema, "users", "role") == ("text", "NO", "'user'::text")
    assert _column_state(schema, "users", "is_active") == ("boolean", "NO", "true")
    assert _user_values(schema, user_id) == ("user", True, 4)


def test_missing_token_version_prerequisite_changes_nothing(legacy_schema):
    schema = legacy_schema
    user_id = _seed_user(schema, token_version=2)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE users DROP COLUMN token_version")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_002.MigrationError, match="token_version INTEGER column is required"):
        _apply(migration_002, schema)

    assert _column_state(schema, "users", "token_version") is None
    assert _column_state(schema, "users", "role") is None
    assert _column_state(schema, "users", "is_active") is None
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, email FROM users WHERE id = %s", (user_id,))
            assert cursor.fetchone() == (user_id, "legacy@example.invalid")
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("alter_sql", "expected_type", "expected_nullable"),
    [
        (("ALTER TABLE users ALTER COLUMN token_version DROP NOT NULL",), "integer", "YES"),
        (
            (
                "ALTER TABLE users ALTER COLUMN token_version DROP DEFAULT",
                "ALTER TABLE users ALTER COLUMN token_version TYPE TEXT USING token_version::text",
            ),
            "text",
            "NO",
        ),
    ],
)
def test_invalid_token_version_prerequisites_change_nothing(
    legacy_schema, alter_sql, expected_type, expected_nullable
):
    schema = legacy_schema
    user_id = _seed_user(schema, token_version=2)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            for statement in alter_sql:
                cursor.execute(statement)
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_002.MigrationError, match="token_version INTEGER column is required"):
        _apply(migration_002, schema)

    token_version = _column_state(schema, "users", "token_version")
    assert token_version[0:2] == (expected_type, expected_nullable)
    assert _column_state(schema, "users", "role") is None
    assert _column_state(schema, "users", "is_active") is None
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT token_version::text FROM users WHERE id = %s", (user_id,))
            assert cursor.fetchone()[0] == "2"
        connection.commit()
    finally:
        connection.close()


def test_ownership_migration_database_failure_rolls_back_not_null_change(legacy_schema):
    schema = legacy_schema
    user_id = _seed_user(schema)
    transaction_id = _seed_transaction(schema, user_id)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE transactions ADD CONSTRAINT fk_transactions_user_id_users "
                "CHECK (amount IS NULL OR amount >= 0)"
            )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(migration_001.MigrationError, match="rolled back"):
        _apply(migration_001, schema)

    assert _column_state(schema, "transactions", "user_id") == ("integer", "YES", None)
    assert _ownership_foreign_keys(schema) == []
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT user_id, description FROM transactions WHERE id = %s",
                (transaction_id,),
            )
            assert cursor.fetchone() == (user_id, "legacy synthetic transaction")
            cursor.execute(
                """SELECT count(*) FROM pg_constraint AS con
                   JOIN pg_class AS relation ON relation.oid = con.conrelid
                   JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                   WHERE namespace.nspname = %s AND relation.relname = 'transactions'
                     AND con.conname = 'fk_transactions_user_id_users'
                     AND con.contype = 'c'""",
                (schema,),
            )
            assert cursor.fetchone()[0] == 1
        connection.commit()
    finally:
        connection.close()


def test_first_admin_bootstrap_persists_only_hashed_password(legacy_schema):
    schema = legacy_schema
    _apply_both(schema)
    password = "synthetic integration password"
    connection = _connect()
    try:
        user_id = bootstrap.provision_first_admin(
            connection, schema, "Synthetic Admin", " Admin@example.invalid ", password
        )
    finally:
        connection.close()

    observer = _connect()
    try:
        with observer.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "SELECT name, email, password_hash, role, is_active "
                    "FROM {}.users WHERE id = %s"
                ).format(sql.Identifier(schema)),
                (user_id,),
            )
            name, email, password_hash, role, active = cursor.fetchone()
        assert (name, email, role, active) == (
            "Synthetic Admin", "admin@example.invalid", "admin", True
        )
        assert password_hash != password
        assert bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
        observer.commit()
    finally:
        observer.close()


def test_second_active_admin_bootstrap_is_refused(legacy_schema):
    schema = legacy_schema
    _apply_both(schema)
    first = _connect()
    try:
        bootstrap.provision_first_admin(
            first, schema, "First Admin", "first@example.invalid", "synthetic password one"
        )
    finally:
        first.close()

    second = _connect()
    try:
        with pytest.raises(bootstrap.AdminBootstrapError, match="active administrator already exists"):
            bootstrap.provision_first_admin(
                second,
                schema,
                "Second Admin",
                "second@example.invalid",
                "synthetic password two",
            )
    finally:
        second.close()

    observer = _connect(schema)
    try:
        with observer.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM users WHERE role = 'admin' AND is_active")
            assert cursor.fetchone()[0] == 1
        observer.commit()
    finally:
        observer.close()


def test_admin_bootstrap_trigger_failure_rolls_back_insert_and_audit(legacy_schema):
    schema = legacy_schema
    _apply_both(schema)
    suffix = uuid.uuid4().hex
    audit_table = f"bootstrap_audit_{suffix}"
    trigger_name = f"bootstrap_failure_trigger_{suffix}"
    function_name = f"bootstrap_failure_function_{suffix}"
    setup = _connect()
    try:
        with setup.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE TABLE {}.{} (email TEXT NOT NULL)").format(
                    sql.Identifier(schema), sql.Identifier(audit_table)
                )
            )
            cursor.execute(
                sql.SQL(
                    "CREATE FUNCTION {}.{}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                    "BEGIN INSERT INTO {}.{} (email) VALUES (NEW.email); "
                    "RAISE EXCEPTION 'synthetic bootstrap audit failure'; "
                    "RETURN NEW; END $$"
                ).format(
                    sql.Identifier(schema),
                    sql.Identifier(function_name),
                    sql.Identifier(schema),
                    sql.Identifier(audit_table),
                )
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TRIGGER {} AFTER INSERT ON {}.users "
                    "FOR EACH ROW EXECUTE FUNCTION {}.{}()"
                ).format(
                    sql.Identifier(trigger_name),
                    sql.Identifier(schema),
                    sql.Identifier(schema),
                    sql.Identifier(function_name),
                )
            )
        setup.commit()
    finally:
        setup.close()

    try:
        connection = _connect()
        try:
            with pytest.raises(bootstrap.AdminBootstrapError, match="rolled back"):
                bootstrap.provision_first_admin(
                    connection,
                    schema,
                    "Synthetic Admin",
                    "trigger-failure@example.invalid",
                    "synthetic integration password",
                )
        finally:
            connection.close()

        observer = _connect()
        try:
            with observer.cursor() as cursor:
                cursor.execute(
                    sql.SQL("SELECT count(*) FROM {}.users WHERE role = 'admin'").format(
                        sql.Identifier(schema)
                    )
                )
                assert cursor.fetchone()[0] == 0
                cursor.execute(
                    sql.SQL("SELECT count(*) FROM {}.{}").format(
                        sql.Identifier(schema), sql.Identifier(audit_table)
                    )
                )
                assert cursor.fetchone()[0] == 0
            observer.commit()
        finally:
            observer.close()
    finally:
        cleanup = _connect()
        try:
            with cleanup.cursor() as cursor:
                cursor.execute(
                    sql.SQL("DROP TRIGGER IF EXISTS {} ON {}.users").format(
                        sql.Identifier(trigger_name), sql.Identifier(schema)
                    )
                )
                cursor.execute(
                    sql.SQL("DROP FUNCTION IF EXISTS {}.{}()").format(
                        sql.Identifier(schema), sql.Identifier(function_name)
                    )
                )
                cursor.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                        sql.Identifier(schema), sql.Identifier(audit_table)
                    )
                )
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise RuntimeError("Safe bootstrap-test cleanup aborted") from None
        finally:
            cleanup.close()
