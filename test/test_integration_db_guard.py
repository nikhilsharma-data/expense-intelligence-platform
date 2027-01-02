"""Unit tests for the dual-mode PostgreSQL integration database target guard."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest


_guard_path = Path(__file__).with_name("test_transaction_ownership_migration.py")
_guard_spec = importlib.util.spec_from_file_location("_migration_001_guard_for_unit", _guard_path)
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)

SYNTHETIC_DEV_HOST = "ep-synthetic-dev-000000.c-1.example-region.aws.neon.tech"


def _clear_guard_env(monkeypatch):
    for name in (
        "TEST_DATABASE_URL",
        "ALLOW_TEST_DB_DESTRUCTIVE_SETUP",
        "ALLOW_NEON_DEV_SCHEMA_TESTS",
        "EXPECTED_NEON_DEV_HOST",
        "PGSSLMODE",
        "PGHOSTADDR",
        "PGSERVICE",
        "PGSERVICEFILE",
    ):
        monkeypatch.delenv(name, raising=False)


def _enable_neon_dev_env(monkeypatch, *, expected_host=SYNTHETIC_DEV_HOST):
    _clear_guard_env(monkeypatch)
    monkeypatch.setenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP", "1")
    monkeypatch.setenv("ALLOW_NEON_DEV_SCHEMA_TESTS", "1")
    monkeypatch.setenv("PGSSLMODE", "require")
    if expected_host is not None:
        monkeypatch.setenv("EXPECTED_NEON_DEV_HOST", expected_host)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:pass@localhost:5432/expense_intelligence_test",
        "postgresql://user:pass@localhost/expense_intelligence_test",
    ],
)
def test_local_mode_accepts_only_exact_localhost_test_target(monkeypatch, url):
    _clear_guard_env(monkeypatch)
    monkeypatch.setenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP", "1")
    monkeypatch.setenv("TEST_DATABASE_URL", url)

    assert _guard._validated_test_url() == (url, "local")


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql://user:pass@localhost:5432/neondb",
        "postgresql://user:pass@localhost:5433/expense_intelligence_test",
        "postgresql://user:pass@localhost:0/expense_intelligence_test",
        "postgresql://user:pass@localhost:5432/expense_intelligence_test?sslmode=disable",
        "postgresql://user:pass@localhost:5432/expense_intelligence_test#frag",
        "http://localhost:5432/expense_intelligence_test",
    ],
)
def test_local_mode_rejects_bad_urls(monkeypatch, bad_url):
    _clear_guard_env(monkeypatch)
    monkeypatch.setenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP", "1")
    monkeypatch.setenv("TEST_DATABASE_URL", bad_url)

    with pytest.raises(RuntimeError):
        _guard._validated_test_url()


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}/neondb",
    ],
)
def test_neon_dev_mode_accepts_only_explicit_configured_direct_dev_endpoint(monkeypatch, url):
    _enable_neon_dev_env(monkeypatch, expected_host=SYNTHETIC_DEV_HOST.upper())
    monkeypatch.setenv("TEST_DATABASE_URL", url)

    assert _guard._validated_test_url() == (url, "neon_dev")


def test_neon_dev_mode_rejects_missing_opt_in(monkeypatch):
    _clear_guard_env(monkeypatch)
    monkeypatch.setenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP", "1")
    monkeypatch.setenv("EXPECTED_NEON_DEV_HOST", SYNTHETIC_DEV_HOST)
    monkeypatch.setenv("PGSSLMODE", "require")
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    )

    with pytest.raises(RuntimeError, match="ALLOW_NEON_DEV_SCHEMA_TESTS=1"):
        _guard._validated_test_url()


@pytest.mark.parametrize(
    ("expected_host", "expected_match"),
    [
        (None, "EXPECTED_NEON_DEV_HOST must be explicitly configured"),
        ("", "EXPECTED_NEON_DEV_HOST must be explicitly configured"),
        ("   ", "EXPECTED_NEON_DEV_HOST must be explicitly configured"),
        ("ep-synthetic-dev-000000-pooler.c-1.example-region.aws.neon.tech", "pooled"),
        ("*.neon.tech", "invalid EXPECTED_NEON_DEV_HOST"),
        ("postgresql://ep-synthetic-dev-000000.c-1.example-region.aws.neon.tech", "invalid EXPECTED_NEON_DEV_HOST"),
        ("ep-synthetic-dev-000000.attacker.invalid", "invalid EXPECTED_NEON_DEV_HOST"),
    ],
)
def test_neon_dev_mode_fails_closed_when_expected_host_missing_or_invalid(
    monkeypatch, expected_host, expected_match
):
    _enable_neon_dev_env(monkeypatch, expected_host=expected_host)
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    )

    with pytest.raises(RuntimeError, match=expected_match):
        _guard._validated_test_url()


@pytest.mark.parametrize(
    ("bad_url", "expected_match"),
    [
        # Pooled DEV endpoint must be rejected
        (
            "postgresql://user:pass@ep-synthetic-dev-000000-pooler.c-1.example-region.aws.neon.tech:5432/neondb",
            "pooled",
        ),
        # Neon PROD-like endpoint must be rejected
        (
            "postgresql://user:pass@ep-prod-primary-999999.c-1.example-region.aws.neon.tech:5432/neondb",
            "does not match EXPECTED_NEON_DEV_HOST",
        ),
        # Unrecognized Neon endpoint must be rejected
        (
            "postgresql://user:pass@ep-other-random-12345.us-east-2.aws.neon.tech:5432/neondb",
            "does not match EXPECTED_NEON_DEV_HOST",
        ),
        # Prefix spoofing must be rejected
        (
            "postgresql://user:pass@ep-synthetic-dev-000000-evil.c-1.example-region.aws.neon.tech:5432/neondb",
            "does not match EXPECTED_NEON_DEV_HOST",
        ),
        (
            "postgresql://user:pass@ep-synthetic-dev-000000.attacker.invalid:5432/neondb",
            "does not match EXPECTED_NEON_DEV_HOST",
        ),
        # Wrong database or path traversal
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/postgres",
            "neondb",
        ),
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb/extra",
            "neondb",
        ),
        # Wrong or zero port rejected (omitted port defaults to 5432)
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5433/neondb",
            "5432",
        ),
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:0/neondb",
            "5432",
        ),
        # Query params and fragment rejected
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb?sslmode=require",
            "query",
        ),
        (
            f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb#anchor",
            "fragment",
        ),
    ],
)
def test_neon_dev_mode_rejects_prod_pooled_unknown_and_malformed_targets(
    monkeypatch, bad_url, expected_match
):
    _enable_neon_dev_env(monkeypatch)
    monkeypatch.setenv("TEST_DATABASE_URL", bad_url)

    with pytest.raises(RuntimeError, match=expected_match):
        _guard._validated_test_url()


@pytest.mark.parametrize("bad_ssl", [None, "", "disable", "allow", "prefer", "verify-full"])
def test_neon_dev_mode_requires_pgsslmode_require(monkeypatch, bad_ssl):
    _enable_neon_dev_env(monkeypatch)
    if bad_ssl is None:
        monkeypatch.delenv("PGSSLMODE", raising=False)
    else:
        monkeypatch.setenv("PGSSLMODE", bad_ssl)
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    )

    with pytest.raises(RuntimeError, match="PGSSLMODE=require"):
        _guard._validated_test_url()


@pytest.mark.parametrize("override", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_guard_rejects_libpq_overrides_in_both_modes(monkeypatch, override):
    _enable_neon_dev_env(monkeypatch)
    monkeypatch.setenv(override, "override-value")
    for url in (
        "postgresql://user:pass@localhost:5432/expense_intelligence_test",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    ):
        monkeypatch.setenv("TEST_DATABASE_URL", url)
        with pytest.raises(RuntimeError, match="libpq"):
            _guard._validated_test_url()


def test_guard_requires_destructive_setup_opt_in(monkeypatch):
    _enable_neon_dev_env(monkeypatch)
    monkeypatch.delenv("ALLOW_TEST_DB_DESTRUCTIVE_SETUP", raising=False)
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    )
    with pytest.raises(RuntimeError, match="ALLOW_TEST_DB_DESTRUCTIVE_SETUP=1"):
        _guard._validated_test_url()


def test_assert_public_setup_allowed_enforces_local_empty_and_preserves_neon_dev():
    local_cur = MagicMock()
    local_cur.fetchone.return_value = (0,)
    _guard._assert_public_setup_allowed(local_cur, "local")
    assert local_cur.execute.call_count == 1

    nonempty_cur = MagicMock()
    nonempty_cur.fetchone.return_value = (3,)
    with pytest.raises(RuntimeError, match="not empty"):
        _guard._assert_public_setup_allowed(nonempty_cur, "local")

    neon_cur = MagicMock()
    _guard._assert_public_setup_allowed(neon_cur, "neon_dev")
    neon_cur.execute.assert_not_called()

    with pytest.raises(RuntimeError, match="unexpected database target mode"):
        _guard._assert_public_setup_allowed(neon_cur, "unknown")


def test_connect_enforces_strict_test_schema_isolation(monkeypatch):
    _enable_neon_dev_env(monkeypatch)
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        f"postgresql://user:pass@{SYNTHETIC_DEV_HOST}:5432/neondb",
    )

    def _mock_conn(identity_row, current_schema_val=None):
        conn = MagicMock()
        cur = MagicMock()
        conn.cursor.return_value.__enter__.return_value = cur
        responses = [identity_row]
        if current_schema_val is not None:
            responses.append((current_schema_val,))
        cur.fetchone.side_effect = responses
        return conn, cur

    # Rejects mismatched server identity (wrong DB or port).
    bad_db_conn, _ = _mock_conn(("postgres", 5432, "198.51.100.1"))
    monkeypatch.setattr(_guard.psycopg2, "connect", lambda _dsn: bad_db_conn)
    with pytest.raises(RuntimeError, match="server identity"):
        _guard._connect()
    bad_db_conn.close.assert_called_once()

    # Does not rely on pg_stat_ssl (Neon terminates TLS at its proxy).
    plain_ok_conn, plain_ok_cur = _mock_conn(("neondb", 5432, "198.51.100.1"))
    monkeypatch.setattr(_guard.psycopg2, "connect", lambda _dsn: plain_ok_conn)
    assert _guard._connect() is plain_ok_conn
    assert not any("pg_stat_ssl" in str(c.args[0]) for c in plain_ok_cur.execute.call_args_list)

    # Rejects schema="public" on Neon DEV.
    pub_conn, _ = _mock_conn(("neondb", 5432, "198.51.100.1"))
    monkeypatch.setattr(_guard.psycopg2, "connect", lambda _dsn: pub_conn)
    with pytest.raises(RuntimeError, match="unexpected test schema name"):
        _guard._connect("public")
    pub_conn.close.assert_called_once()

    # Rejects if current_schema() does not match the isolated test schema.
    schema = "expense_mig_" + "a" * 32
    bad_schema_conn, _ = _mock_conn(("neondb", 5432, "198.51.100.1"), "public")
    monkeypatch.setattr(_guard.psycopg2, "connect", lambda _dsn: bad_schema_conn)
    monkeypatch.setattr(_guard.psycopg2.extensions, "quote_ident", lambda name, _cur: f'"{name}"')
    with pytest.raises(RuntimeError, match="isolate connection search_path"):
        _guard._connect(schema)
    bad_schema_conn.close.assert_called_once()

    # Succeeds when server identity matches and current_schema() matches the isolated schema.
    ok_conn, ok_cur = _mock_conn(("neondb", 5432, "198.51.100.1"), schema)
    monkeypatch.setattr(_guard.psycopg2, "connect", lambda _dsn: ok_conn)
    assert _guard._connect(schema) is ok_conn
    ok_conn.commit.assert_called_once()
    assert any(f'SET search_path TO "{schema}"' in str(c.args[0]) for c in ok_cur.execute.call_args_list)