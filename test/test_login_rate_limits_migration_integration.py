"""Opt-in PostgreSQL integration tests for migration 006 (login_rate_limits).

All connections delegate to migration 001's existing guarded test connector
(exact localhost:5432/expense_intelligence_test validation, loopback check,
forbidden libpq override rejection, and empty public-schema precondition).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import os
import re
import uuid
from pathlib import Path

import dotenv
import pytest
from psycopg2 import sql


_guard_path = Path(__file__).with_name("test_transaction_ownership_migration.py")
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_006", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

migration_001 = _guard.migration
migration_002 = importlib.import_module("scripts.migrations.002_user_roles")
migration_003 = importlib.import_module("scripts.migrations.003_account_currency")
migration_004 = importlib.import_module("scripts.migrations.004_merchant_rules_and_import_metadata")
migration_005 = importlib.import_module("scripts.migrations.005_statement_coverage")
migration_006 = importlib.import_module("scripts.migrations.006_login_rate_limits")

_load_dotenv = dotenv.load_dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
_jwt_secret_was_set = "JWT_SECRET_KEY" in os.environ
if not _jwt_secret_was_set:
    os.environ["JWT_SECRET_KEY"] = "local-integration-test-only-not-secret"
try:
    main = importlib.import_module("main")
finally:
    dotenv.load_dotenv = _load_dotenv
    if not _jwt_secret_was_set:
        os.environ.pop("JWT_SECRET_KEY", None)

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
def migration_006_schema():
    """Create an isolated random schema with legacy tables and migrations 001–005."""
    schema = f"expense_mig_{uuid.uuid4().hex}"
    _, mode = _guard._validated_test_url()
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            _guard._assert_public_setup_allowed(cursor, mode)
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            cursor.execute("SELECT current_schema()")
            if cursor.fetchone()[0] != schema:
                raise RuntimeError("Refusing setup because current_schema did not switch to test schema")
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
                    raise RuntimeError("Refusing cleanup for unexpected schema name")
                for table in (
                    "login_rate_limits",
                    "user_statement_coverage",
                    "user_merchant_rules",
                    "transactions",
                    "users",
                ):
                    cursor.execute(
                        sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                            sql.Identifier(schema), sql.Identifier(table)
                        )
                    )
                cursor.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))
            cleanup.commit()
        finally:
            cleanup.close()


def _apply_001_to_005(schema):
    for mod in (migration_001, migration_002, migration_003, migration_004, migration_005):
        conn = _connect()
        try:
            mod.apply_migration(conn, schema)
        finally:
            conn.close()


def test_migration_006_applies_idempotently_and_passes_validator(migration_006_schema):
    schema = migration_006_schema
    _apply_001_to_005(schema)

    conn = _connect()
    try:
        migration_006.apply_migration(conn, schema)
        migration_006.apply_migration(conn, schema)
    finally:
        conn.close()

    check_conn = _connect(schema)
    try:
        main.validate_login_rate_limits_schema(check_conn)
    finally:
        check_conn.close()


def test_migration_006_rejects_missing_005_without_creating_table(migration_006_schema):
    schema = migration_006_schema
    for mod in (migration_001, migration_002, migration_003, migration_004):
        conn = _connect()
        try:
            mod.apply_migration(conn, schema)
        finally:
            conn.close()

    conn = _connect()
    try:
        with pytest.raises(migration_006.MigrationError, match="migration 005"):
            migration_006.apply_migration(conn, schema)
    finally:
        conn.close()

    verify = _connect(schema)
    try:
        with verify.cursor() as cur:
            cur.execute("SELECT to_regclass('login_rate_limits')")
            assert cur.fetchone()[0] is None
    finally:
        verify.close()


def test_migration_006_constraints_reject_invalid_rows_and_pii_keys(migration_006_schema):
    schema = migration_006_schema
    _apply_001_to_005(schema)
    conn = _connect()
    try:
        migration_006.apply_migration(conn, schema)
    finally:
        conn.close()

    now = datetime.now(timezone.utc)
    valid_key = main._rate_limit_bucket_key("login_ip_email", "10.0.0.1\x00user@example.com")
    test_conn = _connect(schema)
    try:
        with test_conn.cursor() as cur:
            for bad_key, bad_type, bad_count, bad_lock in (
                ("user@example.com", "login_ip_email", 1, None),  # raw email rejected
                ("A" * 64, "login_ip_email", 1, None),  # uppercase rejected
                (valid_key, "unknown_type", 1, None),  # bad bucket_type
                (valid_key, "login_ip_email", -1, None),  # negative count
                (valid_key, "login_ip_email", 1, now - timedelta(minutes=5)),  # lock before window
            ):
                with pytest.raises(Exception):
                    cur.execute(
                        "INSERT INTO login_rate_limits "
                        "(bucket_key, bucket_type, failed_count, window_started_at, locked_until) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (bad_key, bad_type, bad_count, now, bad_lock),
                    )
                test_conn.rollback()
    finally:
        test_conn.close()


def test_migration_006_concurrent_atomic_upserts_and_bounded_cleanup(migration_006_schema):
    schema = migration_006_schema
    _apply_001_to_005(schema)
    conn = _connect()
    try:
        migration_006.apply_migration(conn, schema)
    finally:
        conn.close()

    now = datetime.now(timezone.utc)
    bucket_key = main._rate_limit_bucket_key("login_ip", "198.51.100.7")

    def fail_once(_idx):
        worker = _connect(schema)
        try:
            try:
                main._record_rate_limit_failure(
                    worker,
                    [(bucket_key, "login_ip", main.RATE_LIMIT_LOGIN_IP_MAX_FAILURES)],
                    now,
                    "Locked",
                    "Unavailable",
                )
            except main.HTTPException as exc:
                assert exc.status_code == 429
        finally:
            worker.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(fail_once, range(12)))

    # Seed expired rows and confirm bounded cleanup removes only expired rows.
    check = _connect(schema)
    try:
        with check.cursor() as cur:
            cur.execute(
                "SELECT failed_count FROM login_rate_limits WHERE bucket_key = %s",
                (bucket_key,),
            )
            assert cur.fetchone()[0] == 12
            old_ts = now - timedelta(hours=48)
            for idx in range(3):
                old_key = main._rate_limit_bucket_key("login_ip", f"old-{idx}")
                cur.execute(
                    "INSERT INTO login_rate_limits "
                    "(bucket_key, bucket_type, failed_count, window_started_at, locked_until, updated_at) "
                    "VALUES (%s, 'login_ip', 1, %s, NULL, %s)",
                    (old_key, old_ts, old_ts),
                )
        check.commit()

        fresh_key = main._rate_limit_bucket_key("login_ip", "203.0.113.9")
        main._record_rate_limit_failure(
            check,
            [(fresh_key, "login_ip", main.RATE_LIMIT_LOGIN_IP_MAX_FAILURES)],
            now,
            "Locked",
            "Unavailable",
        )
        with check.cursor() as cur:
            cur.execute("SELECT count(*) FROM login_rate_limits WHERE updated_at < %s", (now - timedelta(hours=24),))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM login_rate_limits WHERE bucket_key IN (%s, %s)", (bucket_key, fresh_key))
            assert cur.fetchone()[0] == 2
    finally:
        check.close()
