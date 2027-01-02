"""Unit tests for migration 006 (login_rate_limits)."""

from contextlib import nullcontext
import importlib
from unittest.mock import MagicMock

import pytest


migration = importlib.import_module("scripts.migrations.006_login_rate_limits")


def test_bucket_key_hex_check_equivalence():
    assert migration._equivalent_bucket_key_hex_check(
        "CHECK ((bucket_key ~ '^[0-9a-f]{64}$'::text))"
    )
    assert migration._equivalent_bucket_key_hex_check(
        "CHECK (bucket_key ~ '^[0-9a-f]{64}$') NOT VALID"
    )
    assert not migration._equivalent_bucket_key_hex_check(
        "CHECK (bucket_key <> '')"
    )
    assert not migration._equivalent_bucket_key_hex_check(
        "CHECK (bucket_key ~ '^[0-9a-f]{32}$')"
    )


def test_bucket_type_check_equivalence():
    assert migration._equivalent_bucket_type_check(
        "CHECK ((bucket_type = ANY (ARRAY['login_ip_email'::text, 'login_ip'::text, 'delete_account_user'::text])))"
    )
    assert migration._equivalent_bucket_type_check(
        "CHECK (bucket_type IN ('login_ip', 'delete_account_user', 'login_ip_email')) NOT VALID"
    )
    assert not migration._equivalent_bucket_type_check(
        "CHECK (bucket_type IN ('login_ip', 'login_ip_email'))"
    )
    assert not migration._equivalent_bucket_type_check(
        "CHECK (bucket_type IN ('login_ip', 'login_ip_email', 'other'))"
    )


def test_failed_count_and_lock_order_check_equivalence():
    assert migration._equivalent_failed_count_check("CHECK ((failed_count >= 0))")
    assert migration._equivalent_failed_count_check("CHECK (0 <= failed_count) NOT VALID")
    assert not migration._equivalent_failed_count_check("CHECK (failed_count > 0)")

    assert migration._equivalent_lock_order_check(
        "CHECK (((locked_until IS NULL) OR (locked_until >= window_started_at)))"
    )
    assert migration._equivalent_lock_order_check(
        "CHECK (window_started_at <= locked_until OR locked_until IS NULL) NOT VALID"
    )
    assert not migration._equivalent_lock_order_check(
        "CHECK (locked_until IS NOT NULL)"
    )


def test_apply_migration_rejects_empty_schema_or_non_idle_connection():
    conn = MagicMock(closed=False)
    conn.get_transaction_status.return_value = 0
    with pytest.raises(migration.MigrationError, match="non-empty"):
        migration.apply_migration(conn, "")

    conn.get_transaction_status.return_value = 2
    with pytest.raises(migration.MigrationError, match="idle"):
        migration.apply_migration(conn, "public")


def test_apply_migration_rejects_missing_migration_005_prerequisite(monkeypatch):
    conn = MagicMock(closed=False)
    conn.get_transaction_status.return_value = 0
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    cursor = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(
        migration._migration_005,
        "_validate_prerequisites",
        lambda _cur, _schema: None,
    )
    cursor.fetchone.return_value = None

    with pytest.raises(migration.MigrationError, match="migration 005"):
        migration.apply_migration(conn, "public")


def test_apply_migration_validates_columns_pk_checks_and_index(monkeypatch):
    conn = MagicMock(closed=False)
    conn.get_transaction_status.return_value = 0
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    cursor = MagicMock()
    conn.cursor.return_value = nullcontext(cursor)
    monkeypatch.setattr(
        migration._migration_005,
        "_validate_prerequisites",
        lambda _cur, _schema: None,
    )

    cursor.fetchone.side_effect = [
        (1,),  # user_statement_coverage exists
        (["bucket_key"],),  # PK
    ]
    cursor.fetchall.side_effect = [
        [
            ("bucket_key", "text", "NO", None),
            ("bucket_type", "text", "NO", None),
            ("failed_count", "integer", "NO", None),
            ("window_started_at", "timestamp with time zone", "NO", None),
            ("locked_until", "timestamp with time zone", "YES", None),
            ("updated_at", "timestamp with time zone", "NO", "now()"),
        ],
        [("login_rate_limits_bucket_key_hex_check", "CHECK ((bucket_key ~ '^[0-9a-f]{64}$'::text))", True)],
        [("login_rate_limits_bucket_type_check", "CHECK ((bucket_type = ANY (ARRAY['login_ip_email'::text, 'login_ip'::text, 'delete_account_user'::text])))", True)],
        [("login_rate_limits_failed_count_check", "CHECK ((failed_count >= 0))", True)],
        [("login_rate_limits_lock_after_window_check", "CHECK (((locked_until IS NULL) OR (locked_until >= window_started_at)))", True)],
        [(True, "btree", ["updated_at", "locked_until"])],
    ]

    migration.apply_migration(conn, "public")

    sql_calls = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert any("CREATE TABLE IF NOT EXISTS" in s for s in sql_calls)
    assert any("CREATE INDEX IF NOT EXISTS" in s for s in sql_calls)


def test_apply_migration_rejects_conflicting_bucket_type_constraint(monkeypatch):
    conn = MagicMock(closed=False)
    conn.get_transaction_status.return_value = 0
    conn.__enter__.return_value = conn
    conn.__exit__.return_value = False
    cursor = MagicMock()
    conn.cursor.return_value = nullcontext(cursor)
    monkeypatch.setattr(
        migration._migration_005,
        "_validate_prerequisites",
        lambda _cur, _schema: None,
    )
    cursor.fetchone.side_effect = [
        (1,),
        (["bucket_key"],),
    ]
    cursor.fetchall.side_effect = [
        [
            ("bucket_key", "text", "NO", None),
            ("bucket_type", "text", "NO", None),
            ("failed_count", "integer", "NO", None),
            ("window_started_at", "timestamp with time zone", "NO", None),
            ("locked_until", "timestamp with time zone", "YES", None),
            ("updated_at", "timestamp with time zone", "NO", "now()"),
        ],
        [("login_rate_limits_bucket_key_hex_check", "CHECK ((bucket_key ~ '^[0-9a-f]{64}$'::text))", True)],
        [("bad_type_check", "CHECK ((bucket_type <> 'other'::text))", True)],
    ]

    with pytest.raises(migration.MigrationError, match="conflicting login_rate_limits.bucket_type"):
        migration.apply_migration(conn, "public")
