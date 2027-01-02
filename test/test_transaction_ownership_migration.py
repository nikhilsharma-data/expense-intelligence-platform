"""Opt-in PostgreSQL tests for migration 001, using isolated synthetic schemas."""

import importlib
import ipaddress
import os
import re
import uuid
from urllib.parse import unquote, urlsplit

import psycopg2
import pytest


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_POSTGRES_INTEGRATION") != "1",
        reason="Set RUN_POSTGRES_INTEGRATION=1 to run PostgreSQL integration tests",
    ),
]

EXPECTED_LOCAL_HOST = "localhost"
EXPECTED_LOCAL_DATABASE = "expense_intelligence_test"
EXPECTED_NEON_DEV_HOST_ENV = "EXPECTED_NEON_DEV_HOST"
EXPECTED_NEON_DEV_DATABASE = "neondb"
EXPECTED_PORT = 5432
_DIRECT_NEON_HOST_RE = re.compile(r"^ep-[a-z0-9-]+(?:\.[a-z0-9-]+)+\.neon\.tech$")

migration = importlib.import_module(
    "scripts.migrations.001_transaction_ownership"
)


def _configured_neon_dev_host():
    """Read and strictly validate the explicitly configured direct Neon DEV hostname."""
    expected = (os.getenv(EXPECTED_NEON_DEV_HOST_ENV) or "").strip().lower()
    if not expected:
        raise RuntimeError(
            "Refusing Neon DEV target: EXPECTED_NEON_DEV_HOST must be explicitly configured"
        )
    if "-pooler" in expected:
        raise RuntimeError(
            "Refusing pooled endpoint in EXPECTED_NEON_DEV_HOST; configure a direct Neon DEV host"
        )
    if not _DIRECT_NEON_HOST_RE.fullmatch(expected):
        raise RuntimeError(
            "Refusing invalid EXPECTED_NEON_DEV_HOST; expected a direct Neon endpoint hostname"
        )
    return expected


def _validated_test_url():
    """Validate TEST_DATABASE_URL strictly for local mode or explicit Neon DEV mode.

    Returns (dsn, mode) where mode is "local" or "neon_dev".
    """
    if os.getenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP") != "1":
        raise RuntimeError(
            "Set ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1 to create isolated test objects"
        )
    if any(os.getenv(name) for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise RuntimeError(
            "Refusing PostgreSQL connection while libpq host or service overrides are configured"
        )
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        raise RuntimeError("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    try:
        parsed = urlsplit(dsn)
        database = unquote(parsed.path.lstrip("/"))
        effective_port = 5432 if parsed.port is None else parsed.port
        host = (parsed.hostname or "").lower()
    except (TypeError, ValueError):
        raise RuntimeError("TEST_DATABASE_URL is not a valid PostgreSQL URL") from None
    if parsed.query or parsed.fragment:
        raise RuntimeError("TEST_DATABASE_URL must not contain query parameters or a fragment")
    if parsed.scheme not in {"postgres", "postgresql"} or effective_port != EXPECTED_PORT:
        raise RuntimeError(
            "Refusing database target; expected postgres(ql):// on port 5432"
        )

    if host == EXPECTED_LOCAL_HOST:
        if database != EXPECTED_LOCAL_DATABASE:
            raise RuntimeError(
                "Refusing database target; expected localhost:5432/expense_intelligence_test"
            )
        return dsn, "local"

    if os.getenv("ALLOW_NEON_DEV_SCHEMA_TESTS") != "1":
        raise RuntimeError(
            "Refusing non-local database target; set ALLOW_NEON_DEV_SCHEMA_TESTS=1 only "
            "for the verified direct Neon DEV endpoint"
        )
    if "-pooler" in host:
        raise RuntimeError(
            "Refusing pooled Neon endpoint; use the direct non-pooler Neon DEV hostname"
        )
    expected_host = _configured_neon_dev_host()
    if host != expected_host:
        raise RuntimeError(
            "Refusing unrecognized database host; TEST_DATABASE_URL host does not match EXPECTED_NEON_DEV_HOST"
        )
    if database != EXPECTED_NEON_DEV_DATABASE:
        raise RuntimeError(
            "Refusing Neon DEV database name; expected neondb"
        )
    if os.getenv("PGSSLMODE") != "require":
        raise RuntimeError(
            "Refusing Neon DEV connection unless PGSSLMODE=require is set separately"
        )
    return dsn, "neon_dev"


def _assert_public_setup_allowed(cursor, mode):
    """Require an empty public schema in local mode; Neon DEV preserves existing public tables."""
    if mode == "neon_dev":
        return
    if mode != "local":
        raise RuntimeError("Refusing setup for unexpected database target mode")
    cursor.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    )
    if cursor.fetchone()[0] != 0:
        raise RuntimeError("Refusing setup because public schema is not empty")


def _connect(schema=None, *, schema_pattern=r"expense_mig_[0-9a-f]{32}"):
    # Recheck the explicit URL and opt-in guards for every connection.
    dsn, mode = _validated_test_url()
    try:
        connection = psycopg2.connect(dsn)
    except Exception:
        raise RuntimeError(
            "Could not connect to the explicitly configured test database"
        ) from None
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_database(), inet_server_port(), inet_server_addr()"
            )
            database, port, address = cursor.fetchone()
            expected_db = EXPECTED_LOCAL_DATABASE if mode == "local" else EXPECTED_NEON_DEV_DATABASE
            if database != expected_db or port != EXPECTED_PORT:
                raise RuntimeError("Connected server identity did not match the approved test target")
            if mode == "local":
                if address is None or not ipaddress.ip_address(address).is_loopback:
                    raise RuntimeError("Connected server is not a loopback PostgreSQL server")
            # Neon terminates TLS at its proxy, so client-to-Neon TLS is enforced via
            # PGSSLMODE=require and the exact direct hostname allowlist rather than pg_stat_ssl.
            if schema is not None:
                if schema == "public" or not re.fullmatch(schema_pattern, schema):
                    raise RuntimeError("Refusing an unexpected test schema name")
                cursor.execute(
                    "SET search_path TO "
                    + psycopg2.extensions.quote_ident(schema, cursor)
                )
                cursor.execute("SELECT current_schema()")
                if cursor.fetchone()[0] != schema:
                    raise RuntimeError("Failed to isolate connection search_path to test schema")
        connection.commit()
        return connection
    except Exception:
        connection.close()
        raise


@pytest.fixture
def migration_schema():
    schema = f"expense_mig_{uuid.uuid4().hex}"
    _, mode = _validated_test_url()
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            _assert_public_setup_allowed(cursor, mode)
            cursor.execute(
                "CREATE SCHEMA " + psycopg2.extensions.quote_ident(schema, cursor)
            )
            cursor.execute(
                "SET search_path TO " + psycopg2.extensions.quote_ident(schema, cursor)
            )
            cursor.execute("SELECT current_schema()")
            if cursor.fetchone()[0] != schema:
                raise RuntimeError("Refusing setup because current_schema did not switch to test schema")
            # Kept in sync with main.startup_db() base table definitions. In
            # particular, this deliberately has no FK or NOT NULL on user_id.
            cursor.execute(
                """CREATE TABLE users (
                       id SERIAL PRIMARY KEY,
                       name TEXT NOT NULL,
                       email TEXT UNIQUE NOT NULL,
                       password_hash TEXT NOT NULL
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
            cursor.execute(
                "CREATE INDEX idx_transactions_user_id ON transactions(user_id)"
            )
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
                    "DROP TABLE IF EXISTS "
                    + psycopg2.extensions.quote_ident(schema, cursor)
                    + ".transactions"
                )
                cursor.execute(
                    "DROP TABLE IF EXISTS "
                    + psycopg2.extensions.quote_ident(schema, cursor)
                    + ".users"
                )
                cursor.execute(
                    "DROP SCHEMA " + psycopg2.extensions.quote_ident(schema, cursor)
                )
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise RuntimeError(
                "Safe migration-test cleanup aborted; no cascading cleanup was performed"
            ) from None
        finally:
            cleanup.close()


def _insert_user_and_transaction(schema, user_id=1):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (id, name, email, password_hash) "
                "VALUES (%s, %s, %s, %s)",
                (user_id, "Synthetic User", f"{uuid.uuid4().hex}@example.invalid", "synthetic"),
            )
            cursor.execute(
                "INSERT INTO transactions (user_id, description) VALUES (%s, %s)",
                (user_id, "synthetic transaction"),
            )
        connection.commit()
    finally:
        connection.close()


def _ownership_state(schema):
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'transactions' "
                "AND column_name = 'user_id'"
            )
            nullable = cursor.fetchone()[0]
            cursor.execute(
                "SELECT count(*) FROM pg_constraint "
                "WHERE conrelid = 'transactions'::regclass AND contype = 'f'"
            )
            fk_count = cursor.fetchone()[0]
            cursor.execute("SELECT user_id, description FROM transactions ORDER BY id")
            rows = cursor.fetchall()
        return nullable, fk_count, rows
    finally:
        connection.close()


def test_clean_schema_migrates_and_cascades(migration_schema):
    schema = migration_schema
    _insert_user_and_transaction(schema)
    connection = _connect()
    try:
        migration.apply_migration(connection, schema)
    finally:
        connection.close()

    nullable, fk_count, rows = _ownership_state(schema)
    assert nullable == "NO"
    assert fk_count == 1
    assert rows == [(1, "synthetic transaction")]

    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            with pytest.raises(psycopg2.IntegrityError):
                cursor.execute(
                    "INSERT INTO transactions (user_id, description) VALUES (%s, %s)",
                    (None, "synthetic null owner"),
                )
        connection.rollback()
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM users WHERE id = %s", (1,))
            cursor.execute("SELECT count(*) FROM transactions")
            assert cursor.fetchone()[0] == 0
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("ownership_value", "diagnostic"),
    [(None, "1 NULL user_id row(s), 0 orphaned"), (999999, "0 NULL user_id row(s), 1 orphaned")],
)
def test_invalid_ownership_aborts_without_data_or_schema_change(
    migration_schema, ownership_value, diagnostic
):
    schema = migration_schema
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO transactions (user_id, description) VALUES (%s, %s)",
                (ownership_value, "synthetic invalid ownership"),
            )
        connection.commit()
    finally:
        connection.close()

    connection = _connect()
    try:
        with pytest.raises(migration.MigrationError, match=re.escape(diagnostic)):
            migration.apply_migration(connection, schema)
    finally:
        connection.close()

    nullable, fk_count, rows = _ownership_state(schema)
    assert nullable == "YES"
    assert fk_count == 0
    assert rows == [(ownership_value, "synthetic invalid ownership")]


def test_migration_rerun_does_not_duplicate_foreign_key(migration_schema):
    schema = migration_schema
    _insert_user_and_transaction(schema)
    for _ in range(2):
        connection = _connect()
        try:
            migration.apply_migration(connection, schema)
        finally:
            connection.close()
    nullable, fk_count, _rows = _ownership_state(schema)
    assert nullable == "NO"
    assert fk_count == 1


def test_conflicting_foreign_key_aborts_without_schema_change(migration_schema):
    schema = migration_schema
    _insert_user_and_transaction(schema)
    connection = _connect(schema)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE transactions ADD CONSTRAINT conflicting_user_fk "
                "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT"
            )
        connection.commit()
    finally:
        connection.close()

    connection = _connect()
    try:
        with pytest.raises(migration.MigrationError, match="Conflicting foreign key"):
            migration.apply_migration(connection, schema)
    finally:
        connection.close()

    nullable, fk_count, rows = _ownership_state(schema)
    assert nullable == "YES"
    assert fk_count == 1
    assert rows == [(1, "synthetic transaction")]
