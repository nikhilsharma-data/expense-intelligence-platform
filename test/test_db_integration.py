"""Opt-in PostgreSQL integration tests for transaction integrity.

These tests use only TEST_DATABASE_URL and require an explicit destructive-setup
opt-in. Ordinary pytest runs collect and skip them without opening a connection.
"""

import asyncio
import importlib.util
import os
import re
import uuid
from datetime import date
from io import BytesIO
from pathlib import Path

import dotenv
import psycopg2
import pytest
from fastapi import HTTPException, Response, UploadFile

_guard_path = Path(__file__).with_name("test_transaction_ownership_migration.py")
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_db", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)


# Importing main normally imports db.py, whose module body loads .env. Prevent
# that side effect when this module imports main. Even if another test imported
# main earlier, this suite's connector accepts no DSN argument and reads only
# the explicitly validated TEST_DATABASE_URL; it never calls the app connector.
_load_dotenv = dotenv.load_dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
_jwt_secret_was_set = "JWT_SECRET_KEY" in os.environ
if not _jwt_secret_was_set:
    os.environ["JWT_SECRET_KEY"] = "integration-test-only-not-for-production"
try:
    import main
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
]

EXPECTED_HOST = _guard.EXPECTED_LOCAL_HOST
EXPECTED_PORT = _guard.EXPECTED_PORT
EXPECTED_DATABASE = _guard.EXPECTED_LOCAL_DATABASE
FAILURE_DESCRIPTION = "integration-trigger-failure"


def _validated_test_url():
    """Delegate to the shared dual-mode (local / explicit Neon DEV) guard."""
    return _guard._validated_test_url()


def _connect(schema=None):
    """Connect only through the shared guarded connector using expense_it_* schemas."""
    return _guard._connect(schema, schema_pattern=r"expense_it_[0-9a-f]{32}")


@pytest.fixture(scope="session")
def test_schema():
    schema = f"expense_it_{uuid.uuid4().hex}"
    _, mode = _validated_test_url()
    conn = _connect()
    try:
        with conn.cursor() as cur:
            _guard._assert_public_setup_allowed(cur, mode)

            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(f'SET search_path TO "{schema}"')
            cur.execute("SELECT current_schema()")
            if cur.fetchone()[0] != schema:
                raise RuntimeError("Refusing setup because current_schema did not switch to test schema")
            cur.execute(
                """
                CREATE TABLE users (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    account_currency TEXT NULL DEFAULT 'INR'
                        CHECK (account_currency IS NULL OR account_currency = 'INR')
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE transactions (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    date DATE,
                    description TEXT,
                    category TEXT,
                    amount NUMERIC,
                    source_transaction_id TEXT NULL,
                    normalized_merchant TEXT NULL,
                    needs_categorization BOOLEAN NOT NULL DEFAULT FALSE,
                    categorization_source TEXT NULL
                        CHECK (categorization_source IS NULL OR categorization_source IN ('keyword_rule', 'merchant_rule', 'manual', 'fallback'))
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE user_merchant_rules (
                    id BIGSERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    normalized_merchant TEXT NOT NULL CHECK (btrim(normalized_merchant) <> ''),
                    display_merchant TEXT NOT NULL CHECK (btrim(display_merchant) <> ''),
                    category TEXT NOT NULL CHECK (category IN (
                        'Income', 'Rent', 'Food', 'Groceries', 'Transport', 'Fuel',
                        'Utilities', 'Healthcare', 'Insurance', 'Investments', 'Subscriptions',
                        'Shopping', 'EMI & Loans', 'Credit Card Payment', 'Cash Withdrawal',
                        'Vehicle', 'Transfers', 'Bank Charges', 'Others'
                    )),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CONSTRAINT user_merchant_rules_user_merchant_key UNIQUE (user_id, normalized_merchant)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE user_statement_coverage (
                    id BIGSERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    period_start DATE NOT NULL,
                    period_end DATE NOT NULL,
                    source TEXT NOT NULL CHECK (source IN ('extracted_metadata', 'user_confirmed')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CHECK (period_end >= period_start)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE password_reset_tokens (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    used_at TIMESTAMPTZ NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE login_rate_limits (
                    bucket_key TEXT PRIMARY KEY
                        CHECK (bucket_key ~ '^[0-9a-f]{64}$'),
                    bucket_type TEXT NOT NULL
                        CHECK (bucket_type IN ('login_ip_email', 'login_ip', 'delete_account_user')),
                    failed_count INTEGER NOT NULL CHECK (failed_count >= 0),
                    window_started_at TIMESTAMPTZ NOT NULL,
                    locked_until TIMESTAMPTZ NULL
                        CHECK (locked_until IS NULL OR locked_until >= window_started_at),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                "CREATE INDEX idx_login_rate_limits_cleanup "
                "ON login_rate_limits (updated_at, locked_until)"
            )
            cur.execute("CREATE INDEX transactions_user_id_test_idx ON transactions(user_id)")
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise
    conn.close()

    try:
        yield schema
    finally:
        cleanup = _connect()
        try:
            with cleanup.cursor() as cur:
                if not re.fullmatch(r"expense_it_[0-9a-f]{32}", schema):
                    raise RuntimeError("Refusing cleanup for an unexpected test schema name")

                # RESTRICT is PostgreSQL's default: any unexpected contents or
                # dependencies outside this schema abort the transaction.
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".login_rate_limits')
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".password_reset_tokens')
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".user_statement_coverage')
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".user_merchant_rules')
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".transactions')
                cur.execute(f'DROP TABLE IF EXISTS "{schema}".users')
                cur.execute(
                    "SELECT proname FROM pg_proc "
                    "JOIN pg_namespace ON pg_namespace.oid = pg_proc.pronamespace "
                    "WHERE nspname = %s "
                    "AND proname ~ '^fail_(insert|user_delete|rule_upsert)_[0-9a-f]{32}$'",
                    (schema,),
                )
                for (function_name,) in cur.fetchall():
                    cur.execute(
                        f'DROP FUNCTION "{schema}"."{function_name}"()'
                    )
                cur.execute(f'DROP SCHEMA "{schema}"')
            cleanup.commit()
        except Exception:
            cleanup.rollback()
            raise RuntimeError(
                "Safe test-schema cleanup aborted; no cascading cleanup was performed"
            ) from None
        finally:
            cleanup.close()


@pytest.fixture
def seeded_users(test_schema):
    schema = test_schema
    conn = _connect(schema)
    suffix = uuid.uuid4().hex
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (name, email, password_hash) VALUES (%s, %s, %s) RETURNING id",
                ("Test User One", f"one-{suffix}@example.invalid", main.hash_password("integration-current-password")),
            )
            first_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO users (name, email, password_hash) VALUES (%s, %s, %s) RETURNING id",
                ("Test User Two", f"two-{suffix}@example.invalid", "synthetic-hash"),
            )
            second_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount) "
                "VALUES (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)",
                (
                    first_id, date(2026, 1, 2), f"old-{suffix}-one", "Other", -10,
                    first_id, date(2026, 1, 3), f"old-{suffix}-two", "Other", -20,
                ),
            )
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount) "
                "VALUES (%s, %s, %s, %s, %s)",
                (second_id, date(2026, 1, 4), f"other-{suffix}", "Other", -30),
            )
        conn.commit()
        yield first_id, second_id, suffix
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM transactions WHERE user_id IN (%s, %s)", (first_id, second_id))
            cur.execute("DELETE FROM users WHERE id IN (%s, %s)", (first_id, second_id))
        conn.commit()
        conn.close()


def _upload(content):
    return UploadFile(filename="replacement.csv", file=BytesIO(content))


def _install_insert_failure(schema):
    conn = _connect(schema)
    function = f"fail_insert_{uuid.uuid4().hex}"
    trigger = f"fail_insert_{uuid.uuid4().hex}"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.description = '{FAILURE_DESCRIPTION}' THEN
                    RAISE EXCEPTION 'injected integration insert failure';
                END IF;
                RETURN NEW;
            END
            $$
            """
        )
        cur.execute(
            f"CREATE TRIGGER {trigger} BEFORE INSERT ON transactions "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    conn.commit()
    conn.close()
    return function, trigger


def _remove_trigger_objects(schema, function, trigger, table):
    conn = _connect(schema)
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
            cur.execute(f"DROP FUNCTION IF EXISTS {function}()")
        conn.commit()
    finally:
        conn.close()


def test_upload_failure_restores_committed_rows(test_schema, seeded_users):
    schema = test_schema
    user_id, _other_id, suffix = seeded_users
    function, trigger = _install_insert_failure(schema)
    upload_conn = _connect(schema)
    upload_cur = upload_conn.cursor()
    csv_data = (
        "date,description,amount\n"
        f"2026-02-01,replacement-{suffix},-40\n"
        f"2026-02-02,{FAILURE_DESCRIPTION},-50\n"
    ).encode()
    try:
        with pytest.raises(HTTPException) as error:
            asyncio.run(
                main.upload_file(
                    user_id,
                    _upload(csv_data),
                    (upload_conn, upload_cur),
                    mode="replace",
                    confirm_replace=True,
                    confirm_inr=True,
                    coverage_start="2026-02-01",
                    coverage_end="2026-02-28",
                )
            )
        assert error.value.status_code == 500
        observer = _connect(schema)
        try:
            with observer.cursor() as cur:
                cur.execute(
                    "SELECT description, amount FROM transactions WHERE user_id = %s ORDER BY description",
                    (user_id,),
                )
                rows = cur.fetchall()
            assert {row[0] for row in rows} == {f"old-{suffix}-one", f"old-{suffix}-two"}
            assert {str(row[1]) for row in rows} == {"-10", "-20"}
        finally:
            observer.close()
    finally:
        upload_cur.close()
        upload_conn.close()
        _remove_trigger_objects(schema, function, trigger, "transactions")


def test_transaction_reads_and_deletes_are_user_scoped(test_schema, seeded_users):
    schema = test_schema
    user_id, other_id, suffix = seeded_users
    handler_conn = _connect(schema)
    handler_cur = handler_conn.cursor()
    try:
        rows = main.get_transactions(response=Response(), user_id=user_id, db=(handler_conn, handler_cur))
        assert {row["description"] for row in rows} == {f"old-{suffix}-one", f"old-{suffix}-two"}
        assert all(f"other-{suffix}" not in row["description"] for row in rows)

        main.delete_transactions(user_id=user_id, db=(handler_conn, handler_cur))
        observer = _connect(schema)
        try:
            with observer.cursor() as cur:
                cur.execute("SELECT user_id, description FROM transactions ORDER BY description")
                remaining = cur.fetchall()
            assert remaining == [(other_id, f"other-{suffix}")]
        finally:
            observer.close()
    finally:
        handler_cur.close()
        handler_conn.close()


def _install_user_delete_failure(schema):
    conn = _connect(schema)
    function = f"fail_user_delete_{uuid.uuid4().hex}"
    trigger = f"fail_user_delete_{uuid.uuid4().hex}"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'injected integration account deletion failure';
            END
            $$
            """
        )
        cur.execute(
            f"CREATE TRIGGER {trigger} BEFORE DELETE ON users "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    conn.commit()
    conn.close()
    return function, trigger


def test_account_deletion_failure_preserves_user_and_transactions(test_schema, seeded_users):
    schema = test_schema
    user_id, _other_id, suffix = seeded_users
    wrong_conn = _connect(schema)
    try:
        with pytest.raises(HTTPException) as wrong_err:
            main.delete_account(
                confirmation=main.DeleteAccountRequest(password="wrong-secret"),
                user_id=user_id,
                db=(wrong_conn, wrong_conn.cursor()),
            )
        assert wrong_err.value.status_code == 403
        assert wrong_err.value.detail == "Password confirmation failed"
    finally:
        wrong_conn.close()

    function, trigger = _install_user_delete_failure(schema)
    handler_conn = None
    try:
        handler_conn = _connect(schema)
        with pytest.raises(HTTPException) as error:
            main.delete_account(
                confirmation=main.DeleteAccountRequest(password="integration-current-password"),
                user_id=user_id,
                db=(handler_conn, handler_conn.cursor()),
            )
        assert error.value.status_code == 500
        observer = _connect(schema)
        try:
            with observer.cursor() as cur:
                cur.execute("SELECT count(*) FROM users WHERE id = %s", (user_id,))
                assert cur.fetchone()[0] == 1
                cur.execute(
                    "SELECT description FROM transactions WHERE user_id = %s ORDER BY description",
                    (user_id,),
                )
                assert [row[0] for row in cur.fetchall()] == [f"old-{suffix}-one", f"old-{suffix}-two"]
                delete_key = main._rate_limit_bucket_key("delete_account_user", str(user_id))
                cur.execute(
                    "SELECT failed_count FROM login_rate_limits WHERE bucket_key = %s",
                    (delete_key,),
                )
                assert cur.fetchone()[0] == 1
        finally:
            observer.close()
    finally:
        try:
            if handler_conn is not None:
                handler_conn.close()
        finally:
            _remove_trigger_objects(schema, function, trigger, "users")


def test_account_deletion_cascades_user_owned_rows_and_clears_rate_limit(test_schema, seeded_users):
    schema = test_schema
    user_id, other_id, suffix = seeded_users
    delete_key = main._rate_limit_bucket_key("delete_account_user", str(user_id))
    other_key = main._rate_limit_bucket_key("delete_account_user", str(other_id))
    seed_conn = _connect(schema)
    try:
        with seed_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_statement_coverage (user_id, period_start, period_end, source) "
                "VALUES (%s, '2026-01-01', '2026-01-31', 'user_confirmed'), "
                "       (%s, '2026-01-01', '2026-01-31', 'user_confirmed')",
                (user_id, other_id),
            )
            cur.execute(
                "INSERT INTO user_merchant_rules (user_id, normalized_merchant, display_merchant, category) "
                "VALUES (%s, %s, 'Alpha Cafe', 'Food'), (%s, %s, 'Beta Cafe', 'Food')",
                (user_id, f"alpha-{suffix}", other_id, f"beta-{suffix}"),
            )
            cur.execute(
                "INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) "
                "VALUES (%s, %s, NOW() + INTERVAL '15 minutes'), (%s, %s, NOW() + INTERVAL '15 minutes')",
                (user_id, f"hash-u1-{suffix}", other_id, f"hash-u2-{suffix}"),
            )
            cur.execute(
                "INSERT INTO login_rate_limits (bucket_key, bucket_type, failed_count, window_started_at) "
                "VALUES (%s, 'delete_account_user', 2, NOW()), (%s, 'delete_account_user', 1, NOW())",
                (delete_key, other_key),
            )
        seed_conn.commit()
    finally:
        seed_conn.close()

    handler_conn = _connect(schema)
    try:
        result = main.delete_account(
            confirmation=main.DeleteAccountRequest(password="integration-current-password"),
            user_id=user_id,
            db=(handler_conn, handler_conn.cursor()),
        )
        assert result == {"message": "Account deleted successfully"}
    finally:
        handler_conn.close()

    observer = _connect(schema)
    try:
        with observer.cursor() as cur:
            for table in ("transactions", "user_statement_coverage", "user_merchant_rules", "password_reset_tokens"):
                cur.execute(f"SELECT count(*) FROM {table} WHERE user_id = %s", (user_id,))
                assert cur.fetchone()[0] == 0
                cur.execute(f"SELECT count(*) FROM {table} WHERE user_id = %s", (other_id,))
                assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM login_rate_limits WHERE bucket_key = %s", (delete_key,))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM login_rate_limits WHERE bucket_key = %s", (other_key,))
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM users WHERE id = %s", (user_id,))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM users WHERE id = %s", (other_id,))
            assert cur.fetchone()[0] == 1
    finally:
        observer.close()


def test_fixture_schema_has_cascade_foreign_key_and_enforces_it(test_schema, seeded_users):
    """Verify only this fixture-created schema, not app startup or Neon."""
    schema = test_schema
    user_id, _other_id, suffix = seeded_users
    conn = _connect(schema)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT constraint_row.confdeltype,
                       array_agg(source_column.attname ORDER BY key_column.position),
                       array_agg(target_column.attname ORDER BY key_column.position)
                FROM pg_constraint AS constraint_row
                JOIN pg_class AS source_table ON source_table.oid = constraint_row.conrelid
                JOIN pg_namespace AS source_schema ON source_schema.oid = source_table.relnamespace
                JOIN pg_class AS target_table ON target_table.oid = constraint_row.confrelid
                JOIN unnest(constraint_row.conkey, constraint_row.confkey)
                     WITH ORDINALITY AS key_column(source_attnum, target_attnum, position) ON TRUE
                JOIN pg_attribute AS source_column
                     ON source_column.attrelid = source_table.oid
                    AND source_column.attnum = key_column.source_attnum
                JOIN pg_attribute AS target_column
                     ON target_column.attrelid = target_table.oid
                    AND target_column.attnum = key_column.target_attnum
                WHERE constraint_row.contype = 'f'
                  AND source_schema.nspname = current_schema()
                  AND source_table.relname = 'transactions'
                  AND target_table.relname = 'users'
                GROUP BY constraint_row.oid, constraint_row.confdeltype
                """
            )
            fk_rows = cur.fetchall()
            assert any(action == "c" and source == ["user_id"] and target == ["id"] for action, source, target in fk_rows)

            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            cur.execute("SELECT count(*) FROM transactions WHERE user_id = %s", (user_id,))
            assert cur.fetchone()[0] == 0
        conn.commit()

        observer = _connect(schema)
        try:
            with observer.cursor() as cur:
                cur.execute("SELECT count(*) FROM transactions WHERE user_id = %s", (user_id,))
                assert cur.fetchone()[0] == 0
        finally:
            observer.close()
    finally:
        conn.close()


def _install_rule_upsert_failure(schema):
    conn = _connect(schema)
    function = f"fail_rule_upsert_{uuid.uuid4().hex}"
    trigger = f"fail_rule_upsert_{uuid.uuid4().hex}"
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'injected integration rule upsert failure';
            END
            $$
            """
        )
        cur.execute(
            f"CREATE TRIGGER {trigger} BEFORE INSERT ON user_merchant_rules "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    conn.commit()
    conn.close()
    return function, trigger


def test_manual_category_update_rolls_back_atomically_on_rule_upsert_failure(
    test_schema, seeded_users
):
    schema = test_schema
    user_id, other_id, suffix = seeded_users
    seed = _connect(schema)
    try:
        with seed.cursor() as cur:
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Others', -40, TRUE) RETURNING id",
                (user_id, date(2026, 2, 1), f"Alpha Bistro {suffix}"),
            )
            tx_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Others', -50, TRUE)",
                (other_id, date(2026, 2, 2), f"Alpha Bistro {suffix}"),
            )
        seed.commit()
    finally:
        seed.close()

    function, trigger = _install_rule_upsert_failure(schema)
    handler_conn = _connect(schema)
    try:
        with pytest.raises(HTTPException) as error:
            main.update_transaction_category(
                tx_id,
                main.CategoryUpdateRequest(
                    category="Food",
                    remember_merchant=True,
                    apply_to_matching=True,
                ),
                user_id=user_id,
                db=(handler_conn, handler_conn.cursor()),
            )
        assert error.value.status_code == 500
        observer = _connect(schema)
        try:
            with observer.cursor() as cur:
                cur.execute(
                    "SELECT category, needs_categorization, categorization_source "
                    "FROM transactions WHERE id = %s",
                    (tx_id,),
                )
                assert cur.fetchone() == ("Others", True, None)
                cur.execute(
                    "SELECT count(*) FROM user_merchant_rules WHERE user_id = %s",
                    (user_id,),
                )
                assert cur.fetchone()[0] == 0
                cur.execute(
                    "SELECT category, needs_categorization FROM transactions WHERE user_id = %s AND description = %s",
                    (other_id, f"Alpha Bistro {suffix}"),
                )
                assert cur.fetchone() == ("Others", True)
        finally:
            observer.close()
    finally:
        handler_conn.close()
        _remove_trigger_objects(schema, function, trigger, "user_merchant_rules")


def test_manual_category_row_locking_isolation_and_forward_only_rules(
    test_schema, seeded_users
):
    schema = test_schema
    user_id, other_id, suffix = seeded_users
    seed = _connect(schema)
    try:
        with seed.cursor() as cur:
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Others', -40, TRUE) RETURNING id",
                (user_id, date(2026, 2, 1), f"Alpha Bistro {suffix}"),
            )
            tx_one = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Others', -45, TRUE) RETURNING id",
                (user_id, date(2026, 2, 2), f"UPI/ALPHA BISTRO {suffix}/1234567890"),
            )
            tx_two = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Shopping', -60, FALSE) RETURNING id",
                (user_id, date(2026, 2, 3), f"Alpha Bistro {suffix}"),
            )
            already_cat = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO transactions (user_id, date, description, category, amount, needs_categorization) "
                "VALUES (%s, %s, %s, 'Others', -70, TRUE) RETURNING id",
                (other_id, date(2026, 2, 4), f"Alpha Bistro {suffix}"),
            )
            other_tx = cur.fetchone()[0]
        seed.commit()
    finally:
        seed.close()

    # Cross-user update fails with 404.
    conn = _connect(schema)
    try:
        with pytest.raises(HTTPException) as not_found:
            main.update_transaction_category(
                other_tx,
                main.CategoryUpdateRequest(category="Food"),
                user_id=user_id,
                db=(conn, conn.cursor()),
            )
        assert not_found.value.status_code == 404
    finally:
        conn.close()

    # Real FOR UPDATE row lock check: lock tx_one in locker, verify NOWAIT fails in contender.
    locker = _connect(schema)
    contender = _connect(schema)
    try:
        with locker.cursor() as cur:
            cur.execute(
                "SELECT id FROM transactions WHERE id = %s AND user_id = %s FOR UPDATE",
                (tx_one, user_id),
            )
            assert cur.fetchone() == (tx_one,)
        with contender.cursor() as cur:
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                cur.execute(
                    "SELECT id FROM transactions WHERE id = %s FOR UPDATE NOWAIT",
                    (tx_one,),
                )
        contender.rollback()
        locker.rollback()
    finally:
        contender.close()
        locker.close()

    # Apply to matching updates only eligible rows for user_id and saves rule.
    conn = _connect(schema)
    try:
        result = main.update_transaction_category(
            tx_one,
            main.CategoryUpdateRequest(
                category="Food", remember_merchant=True, apply_to_matching=True
            ),
            user_id=user_id,
            db=(conn, conn.cursor()),
        )
        assert result["transactions_updated"] == 2
        assert result["merchant_rule_saved"] is True
        rules = main.list_merchant_rules(user_id=user_id, db=(conn, conn.cursor()))
        assert len(rules) == 1
        rule_id = rules[0]["id"]
    finally:
        conn.close()

    # Verify already-categorized row and other user's row are unchanged, and deleting rule is forward-only.
    conn = _connect(schema)
    try:
        with pytest.raises(HTTPException) as cross_rule:
            main.delete_merchant_rule(rule_id, user_id=other_id, db=(conn, conn.cursor()))
        assert cross_rule.value.status_code == 404
        main.delete_merchant_rule(rule_id, user_id=user_id, db=(conn, conn.cursor()))
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, category, needs_categorization, categorization_source "
                "FROM transactions WHERE id IN (%s, %s, %s, %s) ORDER BY id",
                (tx_one, tx_two, already_cat, other_tx),
            )
            assert cur.fetchall() == [
                (tx_one, "Food", False, "manual"),
                (tx_two, "Food", False, "manual"),
                (already_cat, "Shopping", False, None),
                (other_tx, "Others", True, None),
            ]
    finally:
        conn.close()
