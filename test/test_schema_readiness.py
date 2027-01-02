from unittest.mock import MagicMock

import pytest

import main


def _connection_with_ownership_metadata(column_metadata, foreign_key_exists):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [column_metadata, (foreign_key_exists,)]
    return connection, cursor


def _configure_role_readiness(cursor, role_columns=None, invalid_rows=0, constraints=None):
    if role_columns is None:
        role_columns = [
            ("role", "NO", "text", "'user'::text"),
            ("is_active", "NO", "boolean", "true"),
            ("token_version", "NO", "integer", "0"),
        ]
    if constraints is None:
        constraints = [("CHECK ((role = ANY (ARRAY['user'::text, 'admin'::text])))", True)]
    cursor.fetchall.side_effect = [role_columns, constraints]
    existing_fetches = cursor.fetchone.side_effect
    cursor.fetchone.side_effect = (list(existing_fetches) if existing_fetches is not None else []) + [(invalid_rows,)]


def _role_only_connection(role_columns=None, invalid_rows=0, constraints=None):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    _configure_role_readiness(cursor, role_columns, invalid_rows, constraints)
    cursor.fetchone.side_effect = [(invalid_rows,)]
    return connection, cursor


def test_schema_readiness_accepts_nonnull_integer_and_cascade_foreign_key():
    connection, cursor = _connection_with_ownership_metadata(("NO", "integer"), True)

    main.validate_transaction_ownership_schema(connection)

    assert cursor.execute.call_count == 2
    assert "information_schema.columns" in cursor.execute.call_args_list[0].args[0]
    assert "confdeltype = 'c'" in cursor.execute.call_args_list[1].args[0]


@pytest.mark.parametrize(
    "column_metadata",
    [None, ("YES", "integer"), ("NO", "bigint")],
)
def test_schema_readiness_rejects_missing_nullable_or_incompatible_column(column_metadata):
    connection, cursor = _connection_with_ownership_metadata(column_metadata, True)

    with pytest.raises(RuntimeError, match="transactions.user_id"):
        main.validate_transaction_ownership_schema(connection)

    assert cursor.execute.call_count == 1


def test_schema_readiness_rejects_missing_or_non_cascading_foreign_key():
    connection, _cursor = _connection_with_ownership_metadata(("NO", "integer"), False)

    with pytest.raises(RuntimeError, match="ON DELETE CASCADE foreign key"):
        main.validate_transaction_ownership_schema(connection)


def test_startup_creates_owned_transactions_table_and_runs_readiness_check(monkeypatch):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    validation_order = []
    monkeypatch.setattr(main, "get_db_connection", lambda: connection)
    monkeypatch.setattr(
        main,
        "validate_transaction_ownership_schema",
        lambda _connection: validation_order.append("ownership"),
    )
    monkeypatch.setattr(
        main,
        "validate_user_role_schema",
        lambda _connection: validation_order.append("roles"),
    )
    monkeypatch.setattr(
        main,
        "validate_account_currency_schema",
        lambda _connection: validation_order.append("currency"),
    )
    monkeypatch.setattr(
        main,
        "validate_merchant_rules_schema",
        lambda _connection: validation_order.append("merchant_rules"),
    )
    monkeypatch.setattr(
        main,
        "validate_statement_coverage_schema",
        lambda _connection: validation_order.append("statement_coverage"),
    )
    monkeypatch.setattr(
        main,
        "validate_login_rate_limits_schema",
        lambda _connection: validation_order.append("rate_limits"),
    )

    main.startup_db()

    transaction_ddl = next(
        call.args[0]
        for call in cursor.execute.call_args_list
        if "CREATE TABLE IF NOT EXISTS transactions" in call.args[0]
    )
    assert "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE" in transaction_ddl
    users_ddl = next(
        call.args[0]
        for call in cursor.execute.call_args_list
        if "CREATE TABLE IF NOT EXISTS users" in call.args[0]
    )
    assert "role TEXT NOT NULL DEFAULT 'user'" in users_ddl
    assert "CHECK (role IN ('user', 'admin'))" in users_ddl
    assert "is_active BOOLEAN NOT NULL DEFAULT TRUE" in users_ddl
    assert not any(
        "ALTER TABLE transactions" in call.args[0]
        for call in cursor.execute.call_args_list
    )
    assert validation_order == [
        "ownership", "roles", "currency", "merchant_rules", "statement_coverage", "rate_limits"
    ]
    connection.commit.assert_called_once()
    connection.close.assert_called_once()


def test_startup_fails_safely_when_explicit_migration_is_missing(monkeypatch):
    connection, cursor = _connection_with_ownership_metadata(("YES", "integer"), False)
    monkeypatch.setattr(main, "get_db_connection", lambda: connection)

    with pytest.raises(RuntimeError, match="Apply the transaction-ownership migration"):
        main.startup_db()

    # The commit before readiness makes base-table creation persistent.
    connection.commit.assert_called_once()
    connection.rollback.assert_called_once()
    assert not any(
        "ALTER TABLE transactions" in call.args[0]
        for call in cursor.execute.call_args_list
    )
    connection.close.assert_called_once()


def test_startup_fails_safely_when_user_role_migration_is_missing(monkeypatch):
    connection, cursor = _connection_with_ownership_metadata(("NO", "integer"), True)
    cursor.fetchall.side_effect = [[], []]
    monkeypatch.setattr(main, "get_db_connection", lambda: connection)

    with pytest.raises(RuntimeError, match="users.role"):
        main.startup_db()

    connection.commit.assert_called_once()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_user_role_readiness_accepts_only_active_schema_and_validated_role_check():
    connection, cursor = _role_only_connection()

    main.validate_user_role_schema(connection)

    assert "information_schema.columns" in cursor.execute.call_args_list[0].args[0]
    assert "role NOT IN ('user', 'admin')" in cursor.execute.call_args_list[1].args[0]
    assert "pg_constraint" in cursor.execute.call_args_list[2].args[0]


@pytest.mark.parametrize(
    "columns",
    [
        [("role", "YES", "text", "'user'::text"), ("is_active", "NO", "boolean", "true")],
        [("role", "NO", "varchar", "'user'::text"), ("is_active", "NO", "boolean", "true")],
        [("role", "NO", "text", "'admin'::text"), ("is_active", "NO", "boolean", "true")],
        [("role", "NO", "text", "'user'::text"), ("is_active", "YES", "boolean", "true")],
    ],
)
def test_user_role_readiness_rejects_missing_nullable_or_unsafe_columns(columns):
    connection, cursor = _role_only_connection(role_columns=columns)

    with pytest.raises(RuntimeError, match=r"users\.(role|is_active)"):
        main.validate_user_role_schema(connection)


def test_user_role_readiness_rejects_invalid_data_or_missing_constraint():
    connection, cursor = _role_only_connection(invalid_rows=1)
    with pytest.raises(RuntimeError, match="invalid user roles"):
        main.validate_user_role_schema(connection)

    connection, cursor = _role_only_connection(constraints=[])
    with pytest.raises(RuntimeError, match="validated users.role check"):
        main.validate_user_role_schema(connection)


def test_user_role_readiness_requires_nonnull_integer_token_version():
    connection, _cursor = _role_only_connection(
        role_columns=[
            ("role", "NO", "text", "'user'::text"),
            ("is_active", "NO", "boolean", "true"),
            ("token_version", "YES", "bigint", "0"),
        ]
    )

    with pytest.raises(RuntimeError, match="users.token_version as non-null INTEGER"):
        main.validate_user_role_schema(connection)


def test_account_currency_readiness_accepts_nullable_text_with_inr_default():
    connection, cursor = MagicMock(), MagicMock()
    cursor.fetchone.return_value = ("text", "YES", "'INR'::text")
    cursor.fetchall.return_value = [
        ("CHECK ((account_currency IS NULL) OR (account_currency = 'INR'::text))", True)
    ]
    connection.cursor.return_value.__enter__.return_value = cursor

    main.validate_account_currency_schema(connection)

    assert cursor.execute.call_count == 2
    assert cursor.execute.call_args_list[1].args[1] == ("%account_currency%",)


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        ("text", "NO", "'INR'::text"),
        ("varchar", "YES", "'INR'::text"),
        ("text", "YES", None),
    ],
)
def test_account_currency_readiness_rejects_incompatible_column(metadata):
    connection, cursor = MagicMock(), MagicMock()
    cursor.fetchone.return_value = metadata
    connection.cursor.return_value.__enter__.return_value = cursor

    with pytest.raises(RuntimeError, match="users.account_currency"):
        main.validate_account_currency_schema(connection)


def test_account_currency_readiness_rejects_unvalidated_or_conflicting_constraint():
    connection, cursor = MagicMock(), MagicMock()
    cursor.fetchone.return_value = ("text", "YES", "'INR'::text")
    cursor.fetchall.return_value = [
        ("CHECK ((account_currency IS NULL) OR (account_currency = 'INR'::text))", False)
    ]
    connection.cursor.return_value.__enter__.return_value = cursor
    with pytest.raises(RuntimeError, match="validated nullable-INR"):
        main.validate_account_currency_schema(connection)

    cursor.fetchall.return_value = [("CHECK ((account_currency = 'USD'::text))", True)]
    with pytest.raises(RuntimeError, match="conflicting users.account_currency constraint"):
        main.validate_account_currency_schema(connection)


def test_startup_commits_base_schema_before_ordered_readiness_checks(monkeypatch):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    events = []
    connection.commit.side_effect = lambda: events.append("base-commit")
    monkeypatch.setattr(main, "get_db_connection", lambda: connection)
    for name, label in (
        ("validate_transaction_ownership_schema", "ownership"),
        ("validate_user_role_schema", "roles"),
        ("validate_account_currency_schema", "currency"),
        ("validate_merchant_rules_schema", "merchant_rules"),
        ("validate_statement_coverage_schema", "statement_coverage"),
        ("validate_login_rate_limits_schema", "rate_limits"),
    ):
        monkeypatch.setattr(
            main, name, lambda _connection, label=label: events.append(label)
        )

    main.startup_db()

    assert events == [
        "base-commit", "ownership", "roles", "currency", "merchant_rules", "statement_coverage", "rate_limits"
    ]


_CATEGORIES_SQL = ", ".join(
    f"'{cat}'::text"
    for cat in (
        "Income", "Rent", "Food", "Groceries", "Transport", "Fuel",
        "Utilities", "Healthcare", "Insurance", "Investments", "Subscriptions",
        "Shopping", "EMI & Loans", "Credit Card Payment", "Cash Withdrawal",
        "Vehicle", "Transfers", "Bank Charges", "Others",
    )
)
_SOURCE_CHECK_VALID = (
    "CHECK (((categorization_source IS NULL) OR "
    "(categorization_source = ANY (ARRAY['keyword_rule'::text, 'merchant_rule'::text, "
    "'manual'::text, 'fallback'::text]))))"
)
_CATEGORY_CHECK_VALID = f"CHECK ((category = ANY (ARRAY[{_CATEGORIES_SQL}])))"
_NORM_CHECK_VALID = "CHECK ((btrim(normalized_merchant) <> ''::text))"
_DISPLAY_CHECK_VALID = "CHECK ((btrim(display_merchant) <> ''::text))"


def _merchant_rules_readiness_connection(
    *,
    tx_columns=None,
    table_exists=True,
    rule_columns=None,
    constraints=None,
):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    if tx_columns is None:
        tx_columns = [
            ("source_transaction_id", "text", "YES", None),
            ("normalized_merchant", "text", "YES", None),
            ("needs_categorization", "boolean", "NO", "false"),
            ("categorization_source", "text", "YES", None),
        ]
    if rule_columns is None:
        rule_columns = [
            ("id", "bigint", "NO"),
            ("user_id", "integer", "NO"),
            ("normalized_merchant", "text", "NO"),
            ("display_merchant", "text", "NO"),
            ("category", "text", "NO"),
            ("created_at", "timestamp with time zone", "NO"),
        ]
    if constraints is None:
        constraints = [
            ("transactions", "c", None, True, _SOURCE_CHECK_VALID, ["categorization_source"], [], None, None, "public"),
            ("user_merchant_rules", "u", None, True, "UNIQUE (user_id, normalized_merchant)", ["normalized_merchant", "user_id"], [], None, None, "public"),
            ("user_merchant_rules", "f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
            ("user_merchant_rules", "c", None, True, _CATEGORY_CHECK_VALID, ["category"], [], None, None, "public"),
            ("user_merchant_rules", "c", None, True, _NORM_CHECK_VALID, ["normalized_merchant"], [], None, None, "public"),
            ("user_merchant_rules", "c", None, True, _DISPLAY_CHECK_VALID, ["display_merchant"], [], None, None, "public"),
        ]
    cursor.fetchone.return_value = ("user_merchant_rules",) if table_exists else None
    cursor.fetchall.side_effect = [tx_columns, rule_columns, constraints]
    return connection, cursor


def test_merchant_rules_readiness_accepts_complete_migration_004_schema():
    connection, cursor = _merchant_rules_readiness_connection()

    main.validate_merchant_rules_schema(connection)

    assert cursor.execute.call_count == 4


def test_merchant_rules_readiness_rejects_missing_or_incompatible_metadata():
    conn, _ = _merchant_rules_readiness_connection(tx_columns=[])
    with pytest.raises(RuntimeError, match="migration 004"):
        main.validate_merchant_rules_schema(conn)

    conn, _ = _merchant_rules_readiness_connection(
        tx_columns=[
            ("source_transaction_id", "text", "YES", None),
            ("normalized_merchant", "text", "YES", None),
            ("needs_categorization", "boolean", "NO", "true"),
            ("categorization_source", "text", "YES", None),
        ]
    )
    with pytest.raises(RuntimeError, match="default to FALSE"):
        main.validate_merchant_rules_schema(conn)

    conn, _ = _merchant_rules_readiness_connection(table_exists=False)
    with pytest.raises(RuntimeError, match="user_merchant_rules table"):
        main.validate_merchant_rules_schema(conn)

    conn, _ = _merchant_rules_readiness_connection(
        rule_columns=[
            ("id", "bigint", "NO"),
            ("user_id", "integer", "NO"),
            ("normalized_merchant", "text", "YES"),
            ("display_merchant", "text", "NO"),
            ("category", "text", "NO"),
            ("created_at", "timestamp with time zone", "NO"),
        ]
    )
    with pytest.raises(RuntimeError, match="incompatible user_merchant_rules"):
        main.validate_merchant_rules_schema(conn)


def test_merchant_rules_readiness_rejects_missing_unvalidated_or_conflicting_constraints():
    # Unvalidated categorization_source check
    unval_source = [
        ("transactions", "c", None, False, f"{_SOURCE_CHECK_VALID} NOT VALID", ["categorization_source"], [], None, None, "public"),
        ("user_merchant_rules", "u", None, True, "UNIQUE (user_id, normalized_merchant)", ["normalized_merchant", "user_id"], [], None, None, "public"),
        ("user_merchant_rules", "f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
        ("user_merchant_rules", "c", None, True, _CATEGORY_CHECK_VALID, ["category"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _NORM_CHECK_VALID, ["normalized_merchant"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _DISPLAY_CHECK_VALID, ["display_merchant"], [], None, None, "public"),
    ]
    conn, _ = _merchant_rules_readiness_connection(constraints=unval_source)
    with pytest.raises(RuntimeError, match="categorization_source"):
        main.validate_merchant_rules_schema(conn)

    # Missing UNIQUE constraint on user_merchant_rules
    conn, _ = _merchant_rules_readiness_connection(
        constraints=[row for row in unval_source[1:] if row[1] != "u"]
        + [("transactions", "c", None, True, _SOURCE_CHECK_VALID, ["categorization_source"], [], None, None, "public")]
    )
    with pytest.raises(RuntimeError, match="UNIQUE"):
        main.validate_merchant_rules_schema(conn)

    # Non-cascading FK on user_merchant_rules
    restrict_fk = [
        ("transactions", "c", None, True, _SOURCE_CHECK_VALID, ["categorization_source"], [], None, None, "public"),
        ("user_merchant_rules", "u", None, True, "UNIQUE (user_id, normalized_merchant)", ["normalized_merchant", "user_id"], [], None, None, "public"),
        ("user_merchant_rules", "f", "r", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT", ["user_id"], ["id"], "users", "public", "public"),
        ("user_merchant_rules", "c", None, True, _CATEGORY_CHECK_VALID, ["category"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _NORM_CHECK_VALID, ["normalized_merchant"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _DISPLAY_CHECK_VALID, ["display_merchant"], [], None, None, "public"),
    ]
    conn, _ = _merchant_rules_readiness_connection(constraints=restrict_fk)
    with pytest.raises(RuntimeError, match="cascading users.id foreign key"):
        main.validate_merchant_rules_schema(conn)

    # Conflicting category check constraint
    bad_cat = [
        ("transactions", "c", None, True, _SOURCE_CHECK_VALID, ["categorization_source"], [], None, None, "public"),
        ("user_merchant_rules", "u", None, True, "UNIQUE (user_id, normalized_merchant)", ["normalized_merchant", "user_id"], [], None, None, "public"),
        ("user_merchant_rules", "f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
        ("user_merchant_rules", "c", None, True, "CHECK (category <> 'USD')", ["category"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _NORM_CHECK_VALID, ["normalized_merchant"], [], None, None, "public"),
        ("user_merchant_rules", "c", None, True, _DISPLAY_CHECK_VALID, ["display_merchant"], [], None, None, "public"),
    ]
    conn, _ = _merchant_rules_readiness_connection(constraints=bad_cat)
    with pytest.raises(RuntimeError, match="user_merchant_rules.category"):
        main.validate_merchant_rules_schema(conn)


def test_startup_fails_safely_when_migration_004_is_missing(monkeypatch):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(main, "get_db_connection", lambda: connection)
    monkeypatch.setattr(main, "validate_transaction_ownership_schema", lambda _conn: None)
    monkeypatch.setattr(main, "validate_user_role_schema", lambda _conn: None)
    monkeypatch.setattr(main, "validate_account_currency_schema", lambda _conn: None)
    cursor.fetchall.return_value = []

    with pytest.raises(RuntimeError, match="migration 004"):
        main.startup_db()

    connection.commit.assert_called_once()
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()
    assert not any(
        "user_merchant_rules" in str(call.args[0]) and "CREATE TABLE" in str(call.args[0])
        for call in cursor.execute.call_args_list
    )


def _statement_coverage_readiness_connection(
    *,
    table_exists=True,
    columns=None,
    constraints=None,
):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    if columns is None:
        columns = [
            ("id", "bigint", "NO"),
            ("user_id", "integer", "NO"),
            ("period_start", "date", "NO"),
            ("period_end", "date", "NO"),
            ("source", "text", "NO"),
            ("created_at", "timestamp with time zone", "NO"),
        ]
    if constraints is None:
        constraints = [
            ("f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
            ("c", None, True, "CHECK ((period_end >= period_start))", ["period_end", "period_start"], [], None, None, "public"),
            ("c", None, True, "CHECK ((source = ANY (ARRAY['extracted_metadata'::text, 'user_confirmed'::text])))", ["source"], [], None, None, "public"),
        ]
    cursor.fetchone.return_value = ("user_statement_coverage",) if table_exists else None
    cursor.fetchall.side_effect = [columns, constraints]
    return connection, cursor


def test_statement_coverage_readiness_accepts_complete_migration_005_schema():
    conn, cur = _statement_coverage_readiness_connection()
    main.validate_statement_coverage_schema(conn)
    assert cur.execute.call_count == 3


def test_statement_coverage_readiness_rejects_missing_unvalidated_or_conflicting():
    conn, _ = _statement_coverage_readiness_connection(table_exists=False)
    with pytest.raises(RuntimeError, match="migration 005"):
        main.validate_statement_coverage_schema(conn)

    conn, _ = _statement_coverage_readiness_connection(
        columns=[
            ("id", "bigint", "NO"),
            ("user_id", "integer", "NO"),
            ("period_start", "text", "NO"),
            ("period_end", "date", "NO"),
            ("source", "text", "NO"),
            ("created_at", "timestamp with time zone", "NO"),
        ]
    )
    with pytest.raises(RuntimeError, match="incompatible user_statement_coverage"):
        main.validate_statement_coverage_schema(conn)

    conn, _ = _statement_coverage_readiness_connection(
        constraints=[
            ("f", "r", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT", ["user_id"], ["id"], "users", "public", "public"),
            ("c", None, True, "CHECK ((period_end >= period_start))", ["period_end", "period_start"], [], None, None, "public"),
            ("c", None, True, "CHECK ((source = ANY (ARRAY['extracted_metadata'::text, 'user_confirmed'::text])))", ["source"], [], None, None, "public"),
        ]
    )
    with pytest.raises(RuntimeError, match="cascading users.id foreign key"):
        main.validate_statement_coverage_schema(conn)

    conn, _ = _statement_coverage_readiness_connection(
        constraints=[
            ("f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
            ("c", None, False, "CHECK ((period_end >= period_start)) NOT VALID", ["period_end", "period_start"], [], None, None, "public"),
            ("c", None, True, "CHECK ((source = ANY (ARRAY['extracted_metadata'::text, 'user_confirmed'::text])))", ["source"], [], None, None, "public"),
        ]
    )
    with pytest.raises(RuntimeError, match="period order"):
        main.validate_statement_coverage_schema(conn)

    conn, _ = _statement_coverage_readiness_connection(
        constraints=[
            ("f", "c", True, "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE", ["user_id"], ["id"], "users", "public", "public"),
            ("c", None, True, "CHECK ((period_end >= period_start))", ["period_end", "period_start"], [], None, None, "public"),
            ("c", None, True, "CHECK (source <> 'inferred')", ["source"], [], None, None, "public"),
        ]
    )
    with pytest.raises(RuntimeError, match="source"):
        main.validate_statement_coverage_schema(conn)


def _login_rate_limits_readiness_connection(
    *,
    table_exists=True,
    columns=None,
    pk_cols=None,
    checks=None,
    indexes=None,
):
    connection, cursor = MagicMock(), MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    if columns is None:
        columns = [
            ("bucket_key", "text", "NO", None),
            ("bucket_type", "text", "NO", None),
            ("failed_count", "integer", "NO", None),
            ("window_started_at", "timestamp with time zone", "NO", None),
            ("locked_until", "timestamp with time zone", "YES", None),
            ("updated_at", "timestamp with time zone", "NO", "now()"),
        ]
    if pk_cols is None:
        pk_cols = ["bucket_key"]
    if checks is None:
        checks = [
            ("CHECK ((bucket_key ~ '^[0-9a-f]{64}$'::text))", True),
            ("CHECK ((bucket_type = ANY (ARRAY['login_ip_email'::text, 'login_ip'::text, 'delete_account_user'::text])))", True),
            ("CHECK ((failed_count >= 0))", True),
            ("CHECK (((locked_until IS NULL) OR (locked_until >= window_started_at)))", True),
        ]
    if indexes is None:
        indexes = [(True, "btree", ["updated_at", "locked_until"])]
    cursor.fetchone.side_effect = [
        (1,) if table_exists else None,
        (pk_cols,) if pk_cols is not None else None,
    ]
    cursor.fetchall.side_effect = [columns, checks, indexes]
    return connection, cursor


def test_login_rate_limits_readiness_accepts_complete_migration_006_schema():
    conn, cur = _login_rate_limits_readiness_connection()
    main.validate_login_rate_limits_schema(conn)
    assert cur.execute.call_count == 5


def test_login_rate_limits_readiness_rejects_missing_or_incompatible_objects():
    conn, _ = _login_rate_limits_readiness_connection(table_exists=False)
    with pytest.raises(RuntimeError, match="migration 006"):
        main.validate_login_rate_limits_schema(conn)

    conn, _ = _login_rate_limits_readiness_connection(
        columns=[
            ("bucket_key", "text", "NO", None),
            ("bucket_type", "text", "NO", None),
            ("failed_count", "text", "NO", None),
            ("window_started_at", "timestamp with time zone", "NO", None),
            ("locked_until", "timestamp with time zone", "YES", None),
            ("updated_at", "timestamp with time zone", "NO", "now()"),
        ]
    )
    with pytest.raises(RuntimeError, match="failed_count"):
        main.validate_login_rate_limits_schema(conn)

    conn, _ = _login_rate_limits_readiness_connection(pk_cols=["bucket_type"])
    with pytest.raises(RuntimeError, match="PRIMARY KEY"):
        main.validate_login_rate_limits_schema(conn)

    conn, _ = _login_rate_limits_readiness_connection(
        checks=[
            ("CHECK ((bucket_key ~ '^[0-9a-f]{64}$'::text))", True),
            ("CHECK ((bucket_type = ANY (ARRAY['login_ip_email'::text, 'login_ip'::text, 'delete_account_user'::text])))", False),
            ("CHECK ((failed_count >= 0))", True),
            ("CHECK (((locked_until IS NULL) OR (locked_until >= window_started_at)))", True),
        ]
    )
    with pytest.raises(RuntimeError, match="bucket_type"):
        main.validate_login_rate_limits_schema(conn)

    conn, _ = _login_rate_limits_readiness_connection(indexes=[])
    with pytest.raises(RuntimeError, match="cleanup index"):
        main.validate_login_rate_limits_schema(conn)
