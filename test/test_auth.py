from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

import main


def _db_for_token_version(version, role="user", is_active=True):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (version, role, is_active, "Test User", "person@example.com")
    return conn


def _credentials(payload):
    token = jwt.encode(payload, main.JWT_SECRET_KEY, algorithm=main.JWT_ALGORITHM)
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def _request():
    return Request({"type": "http", "headers": [], "method": "GET", "path": "/", "query_string": b""})


def _connection_with_token_version(version, handler_row=None):
    conn = MagicMock()
    auth_cursor = MagicMock()
    auth_cursor.fetchone.return_value = (version, "user", True, "Test User", "person@example.com")
    conn.cursor.return_value.__enter__.return_value = auth_cursor
    conn.cursor.return_value.fetchone.return_value = handler_row
    return conn


def test_auth_requires_bearer_credentials():
    with pytest.raises(HTTPException) as error:
        main.get_current_user_id(_request(), None)
    assert error.value.status_code == 401


def test_login_failure_does_not_reveal_account_existence(monkeypatch):
    dummy_calls = []
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, "_record_rate_limit_failure", lambda *_args, **_kwargs: None)

    def fake_verify(password, hashed):
        dummy_calls.append((password, hashed))
        return False

    monkeypatch.setattr(main, "verify_password", fake_verify)

    unknown_cursor = MagicMock()
    unknown_cursor.fetchone.return_value = None
    with pytest.raises(HTTPException) as unknown_error:
        main.login(main.LoginRequest(email="person@example.com", password="password"), (MagicMock(), unknown_cursor))

    inactive_cursor = MagicMock()
    inactive_cursor.fetchone.return_value = (8, "Inactive", "inactive-hash", False, 0)
    with pytest.raises(HTTPException) as inactive_error:
        main.login(main.LoginRequest(email="inactive@example.com", password="password"), (MagicMock(), inactive_cursor))

    existing_cursor = MagicMock()
    existing_cursor.fetchone.return_value = (7, "Person", "stored-hash", True, 0)
    with pytest.raises(HTTPException) as wrong_password_error:
        main.login(main.LoginRequest(email="person@example.com", password="wrong-password"), (MagicMock(), existing_cursor))

    assert unknown_error.value.status_code == inactive_error.value.status_code == wrong_password_error.value.status_code == 401
    assert unknown_error.value.detail == inactive_error.value.detail == wrong_password_error.value.detail == "Invalid email or password"
    # Dummy bcrypt check exercised for both unknown and inactive users.
    assert dummy_calls[0][1] == main._DUMMY_PASSWORD_HASH
    assert dummy_calls[1][1] == main._DUMMY_PASSWORD_HASH
    assert dummy_calls[2][1] == "stored-hash"


def test_auth_rejects_invalid_and_expired_tokens(monkeypatch):
    with pytest.raises(HTTPException) as invalid:
        main.get_current_user_id(
            _request(),
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="not-a-jwt"),
        )
    assert invalid.value.status_code == 401

    expired = _credentials({"sub": "7", "token_version": 0, "exp": datetime.now(timezone.utc) - timedelta(minutes=1)})
    with pytest.raises(HTTPException) as error:
        main.get_current_user_id(_request(), expired)
    assert error.value.status_code == 401


def test_auth_validates_subject_and_token_version(monkeypatch):
    conn = _db_for_token_version(2)
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    valid = _credentials({"sub": "7", "token_version": 2, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)})
    valid_request = _request()
    assert main.get_current_user_id(valid_request, valid) == 7
    conn.close()

    malformed_subject = _credentials({"sub": "not-an-id", "token_version": 2, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)})
    with pytest.raises(HTTPException) as error:
        main.get_current_user_id(_request(), malformed_subject)
    assert error.value.status_code == 401

    invalidated = _credentials({"sub": "7", "token_version": 1, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)})
    with pytest.raises(HTTPException) as error:
        main.get_current_user_id(_request(), invalidated)
    assert error.value.status_code == 401


def test_auth_rejects_token_after_account_deletion(monkeypatch):
    conn = _db_for_token_version(None)
    conn.cursor.return_value.__enter__.return_value.fetchone.return_value = None
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    token = _credentials({"sub": "7", "token_version": 0, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)})
    with pytest.raises(HTTPException) as error:
        main.get_current_user_id(_request(), token)
    assert error.value.status_code == 401


def test_auth_database_failure_rolls_back_and_closes_new_request_connection(monkeypatch):
    conn = MagicMock()
    auth_cursor = MagicMock()
    auth_cursor.execute.side_effect = RuntimeError("simulated token lookup failure")
    conn.cursor.return_value.__enter__.return_value = auth_cursor
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    request = _request()
    token = _credentials(
        {
            "sub": "73",
            "token_version": 1,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )

    with pytest.raises(RuntimeError, match="simulated token lookup failure"):
        main.get_current_user_id(request, token)

    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
    assert request.state.db_connection is None


def test_all_user_data_routes_depend_on_verified_identity():
    protected_paths = {
        "/upload", "/delete-transactions", "/delete-account", "/summary",
        "/transactions", "/category-breakdown", "/monthly-trend", "/insights",
        "/forecast", "/anomalies", "/dashboard-overview", "/logout",
    }
    routes = {route.path: route for route in main.app.routes if getattr(route, "path", None)}
    for path in protected_paths:
        route = routes[path]
        assert any(dependency.call is main.get_current_user_id for dependency in route.dependant.dependencies)
        assert any(dependency.call is main.get_db for dependency in route.dependant.dependencies)
    for path in ("/admin/overview", "/admin/users"):
        assert any(dependency.call is main.require_admin for dependency in routes[path].dependant.dependencies)
        assert any(dependency.call is main.get_db for dependency in routes[path].dependant.dependencies)
    assert any(dependency.call is main.get_current_principal for dependency in routes["/me"].dependant.dependencies)
    assert "/research-evaluation" not in routes


def test_authenticated_http_request_shares_one_database_connection(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    conn = MagicMock()
    auth_cursor = MagicMock()
    auth_cursor.fetchone.return_value = (6, "user", True, "Test User", "person@example.com")
    conn.cursor.return_value.__enter__.return_value = auth_cursor
    handler_cursor = conn.cursor.return_value
    handler_cursor.fetchone.return_value = (100, -25, 125)
    connection_factory = MagicMock(return_value=conn)
    monkeypatch.setattr(main, "get_db_connection", connection_factory)
    token = jwt.encode(
        {
            "sub": "73",
            "token_version": 6,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        main.JWT_SECRET_KEY,
        algorithm=main.JWT_ALGORITHM,
    )

    response = TestClient(main.app).get(
        "/summary",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["total_income"] == 125
    connection_factory.assert_called_once()
    assert auth_cursor.execute.call_args.args[1] == (73,)
    assert handler_cursor.execute.call_args.args[1] == (73,)
    conn.close.assert_called_once()
    handler_cursor.close.assert_called_once()


def test_logout_endpoint_rejects_unauthenticated_http_request(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    connection = MagicMock(side_effect=AssertionError("database must not be accessed"))
    monkeypatch.setattr(main, "get_db_connection", connection)

    response = TestClient(main.app).post("/logout")

    assert response.status_code == 401
    connection.assert_not_called()


def test_authenticated_logout_increments_token_version_and_commits(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    logout_conn = _connection_with_token_version(4)
    logout_cursor = logout_conn.cursor.return_value
    logout_cursor.fetchone.return_value = (73,)
    connection_factory = MagicMock(return_value=logout_conn)
    monkeypatch.setattr(main, "get_db_connection", connection_factory)
    credentials = _credentials(
        {
            "sub": "73",
            "token_version": 4,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )

    response = TestClient(main.app).post(
        "/logout",
        headers={"Authorization": f"Bearer {credentials.credentials}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "message": "Logged out; server-side sessions have been revoked."
    }
    sql, params = logout_cursor.execute.call_args.args
    assert "UPDATE users" in sql
    assert "token_version = token_version + 1" in sql
    assert params == (73,)
    logout_conn.commit.assert_called_once()
    logout_conn.rollback.assert_not_called()
    connection_factory.assert_called_once()
    logout_conn.close.assert_called_once()


def test_logout_rejects_reuse_of_the_same_jwt_on_protected_endpoint(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    logout_conn = _connection_with_token_version(4)
    logout_cursor = logout_conn.cursor.return_value
    logout_cursor.fetchone.return_value = (73,)
    after_logout_conn = _connection_with_token_version(5)
    connections = []

    def connection_factory():
        conn = logout_conn if not connections else after_logout_conn
        connections.append(conn)
        return conn

    monkeypatch.setattr(main, "get_db_connection", connection_factory)
    credentials = _credentials(
        {
            "sub": "73",
            "token_version": 4,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )
    headers = {"Authorization": f"Bearer {credentials.credentials}"}
    client = TestClient(main.app)

    logout_response = client.post("/logout", headers=headers)
    protected_response = client.get("/summary", headers=headers)

    assert logout_response.status_code == 200
    assert protected_response.status_code == 401
    assert protected_response.json()["detail"] == "Authentication token has been invalidated"
    assert len(connections) == 2
    logout_conn.commit.assert_called_once()
    assert logout_conn.close.call_count == 1
    assert after_logout_conn.close.call_count == 1


def test_logout_database_failure_rolls_back_and_returns_safe_error():
    conn = MagicMock()
    cursor = MagicMock()
    cursor.execute.side_effect = RuntimeError("private database detail")

    with pytest.raises(HTTPException) as error:
        main.logout(73, (conn, cursor))

    assert error.value.status_code == 500
    assert "private database detail" not in error.value.detail
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


class _FakeRateLimitStore:
    """In-memory simulation matching login_rate_limits SQL semantics for unit tests."""

    def __init__(self):
        self.rows = {}

    def check(self, _conn, bucket_keys, now, detail, _unavailable):
        active = [
            self.rows[k]["locked_until"]
            for k in bucket_keys
            if k in self.rows and self.rows[k]["locked_until"] and self.rows[k]["locked_until"] > now
        ]
        if active:
            main._raise_rate_limited(max(active), now, detail)

    def record(self, _conn, buckets, now, lock_detail, _unavailable):
        locks = []
        for key, btype, max_failures in buckets:
            row = self.rows.get(key)
            if row is None or (row["window_started_at"] + timedelta(seconds=main.RATE_LIMIT_WINDOW_SECONDS) <= now and not (row["locked_until"] and row["locked_until"] > now)):
                row = {"bucket_type": btype, "failed_count": 1, "window_started_at": now, "locked_until": None}
            elif row["locked_until"] and row["locked_until"] > now:
                pass
            else:
                row["failed_count"] += 1
            if row["failed_count"] >= max_failures and not (row["locked_until"] and row["locked_until"] > now):
                row["locked_until"] = now + timedelta(seconds=main.RATE_LIMIT_WINDOW_SECONDS)
            self.rows[key] = row
            if row["locked_until"] and row["locked_until"] > now:
                locks.append(row["locked_until"])
        if locks:
            main._raise_rate_limited(max(locks), now, lock_detail)

    def clear(self, _conn, bucket_key, _unavailable, *, commit=True):
        self.rows.pop(bucket_key, None)


def _fake_request(client_host, forwarded_for=None):
    headers = {"x-forwarded-for": forwarded_for} if forwarded_for else {}
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/login",
            "client": (client_host, 12345),
            "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
        }
    )


def test_rate_limit_bucket_keys_are_hmac_sha256_digests_without_pii():
    email = "victim@example.com"
    ip = "203.0.113.10"
    key1 = main._rate_limit_bucket_key("login_ip_email", f"{ip}\x00{email}")
    key2 = main._rate_limit_bucket_key("login_ip", ip)
    assert len(key1) == 64 and key1 == key1.lower()
    assert len(key2) == 64 and key2 != key1
    assert email not in key1 and ip not in key1 and ip not in key2
    assert all(ch in "0123456789abcdef" for ch in key1)
    assert key1 != __import__("hashlib").sha256(f"{ip}\x00{email}".encode()).hexdigest()


def test_login_rate_limit_locks_after_threshold_and_ignores_spoofed_xff(monkeypatch):
    store = _FakeRateLimitStore()
    monkeypatch.setattr(main, "ENABLE_IP_RATE_LIMIT", True)
    monkeypatch.setattr(main, "_check_rate_limits", store.check)
    monkeypatch.setattr(main, "_record_rate_limit_failure", store.record)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", store.clear)
    verify_calls = []
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: (verify_calls.append(pw) or pw == "good-pw"))

    cur = MagicMock()
    cur.fetchone.return_value = (11, "Victim", "stored-hash", True, 0)
    conn = MagicMock()

    # Rotate spoofed X-Forwarded-For headers from the SAME peer IP -> still locked at 10!
    for i in range(9):
        req = _fake_request("198.51.100.5", forwarded_for=f"10.0.0.{i}")
        with pytest.raises(HTTPException) as err:
            main.login(main.LoginRequest(email="victim@example.com", password="bad-pw"), (conn, cur), req)
        assert err.value.status_code == 401

    req_10 = _fake_request("198.51.100.5", forwarded_for="10.0.0.99")
    with pytest.raises(HTTPException) as lock_err:
        main.login(main.LoginRequest(email="victim@example.com", password="bad-pw"), (conn, cur), req_10)
    assert lock_err.value.status_code == 429
    assert int(lock_err.value.headers["Retry-After"]) >= 1

    # 11th request while locked must return 429 BEFORE calling verify_password.
    before_calls = len(verify_calls)
    with pytest.raises(HTTPException) as blocked_err:
        main.login(main.LoginRequest(email="victim@example.com", password="good-pw"), (conn, cur), req_10)
    assert blocked_err.value.status_code == 429
    assert len(verify_calls) == before_calls

    # Victim logging in from a DIFFERENT IP is NOT locked out!
    legit_req = _fake_request("203.0.113.42")
    ok = main.login(main.LoginRequest(email="victim@example.com", password="good-pw"), (conn, cur), legit_req)
    assert ok["status"] == "success"

    # Stored keys contain only 64-char hex digests, never raw email or IP.
    assert all(len(k) == 64 and "victim" not in k and "198.51" not in k for k in store.rows)


def test_login_rate_limit_ip_ceiling_and_selective_clear(monkeypatch):
    store = _FakeRateLimitStore()
    monkeypatch.setattr(main, "ENABLE_IP_RATE_LIMIT", True)
    monkeypatch.setattr(main, "_check_rate_limits", store.check)
    monkeypatch.setattr(main, "_record_rate_limit_failure", store.record)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", store.clear)
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: pw == "good-pw")

    cur = MagicMock()
    cur.fetchone.return_value = (11, "User", "stored-hash", True, 0)
    conn = MagicMock()
    req = _fake_request("198.51.100.77")

    # Fail 5 times on account A, then succeed on account B -> account A's failures stay!
    for _ in range(5):
        with pytest.raises(HTTPException) as err:
            main.login(main.LoginRequest(email="a@example.com", password="wrong"), (conn, cur), req)
        assert err.value.status_code == 401
    main.login(main.LoginRequest(email="b@example.com", password="good-pw"), (conn, cur), req)
    key_a = main._rate_limit_bucket_key("login_ip_email", "198.51.100.77\x00a@example.com")
    assert store.rows[key_a]["failed_count"] == 5

    # Spray distinct emails from same IP until hitting the 30-attempt IP ceiling.
    hit_ip_lock = False
    for idx in range(30):
        try:
            main.login(main.LoginRequest(email=f"spray{idx}@example.com", password="wrong"), (conn, cur), req)
        except HTTPException as err:
            if err.status_code == 429:
                hit_ip_lock = True
                assert int(err.headers["Retry-After"]) >= 1
                break
            assert err.status_code == 401
    assert hit_ip_lock


def test_login_rate_limit_window_expiry_allows_success(monkeypatch):
    store = _FakeRateLimitStore()
    monkeypatch.setattr(main, "ENABLE_IP_RATE_LIMIT", True)
    monkeypatch.setattr(main, "_check_rate_limits", store.check)
    monkeypatch.setattr(main, "_record_rate_limit_failure", store.record)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", store.clear)
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: pw == "good-pw")

    cur = MagicMock()
    cur.fetchone.return_value = (11, "User", "stored-hash", True, 0)
    conn = MagicMock()
    req = _fake_request("203.0.113.55")
    key = main._rate_limit_bucket_key("login_ip_email", "203.0.113.55\x00user@example.com")
    past = datetime.now(timezone.utc) - timedelta(minutes=20)
    store.rows[key] = {"bucket_type": "login_ip_email", "failed_count": 10, "window_started_at": past, "locked_until": past + timedelta(minutes=15)}

    ok = main.login(main.LoginRequest(email="user@example.com", password="good-pw"), (conn, cur), req)
    assert ok["status"] == "success"
    assert key not in store.rows


def test_login_rate_limit_storage_failure_fails_closed(monkeypatch):
    called = []
    monkeypatch.setattr(main, "verify_password", lambda *_a: called.append(True))
    cur = MagicMock()
    cur.fetchone.return_value = (11, "User", "stored-hash", True, 0)
    broken_conn = MagicMock()
    broken_cur = MagicMock()
    broken_cur.execute.side_effect = RuntimeError("rate limit db down")
    broken_conn.cursor.return_value.__enter__.return_value = broken_cur
    req = _fake_request("203.0.113.55")

    with pytest.raises(HTTPException) as err:
        main.login(main.LoginRequest(email="user@example.com", password="good-pw"), (broken_conn, cur), req)
    assert err.value.status_code == 503
    assert called == []


def test_login_http_injects_request_for_rate_limiting(monkeypatch):
    monkeypatch.setattr(main.app.router, "on_startup", [])
    seen = {}
    conn = MagicMock()
    cur = MagicMock()
    cur.fetchone.return_value = (11, "User", "stored-hash", True, 0)
    conn.cursor.return_value = cur
    monkeypatch.setattr(main, "get_db_connection", lambda: conn)
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: pw == "good-pw")

    def fake_check(_conn, bucket_keys, *_args, **_kwargs):
        seen["bucket_keys"] = list(bucket_keys)

    def fake_clear(_conn, bucket_key, *_args, **_kwargs):
        seen["cleared_key"] = bucket_key

    monkeypatch.setattr(main, "_check_rate_limits", fake_check)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", fake_clear)

    # Default mode (ENABLE_IP_RATE_LIMIT=False): per-email HMAC bucket only, no global proxy-IP bucket.
    assert main.ENABLE_IP_RATE_LIMIT is False
    response = TestClient(main.app).post(
        "/login",
        json={"email": "user@example.com", "password": "good-pw"},
        headers={"X-Forwarded-For": "10.0.0.99"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "success"
    email_only_key = main._rate_limit_bucket_key("login_ip_email", "user@example.com")
    assert seen["bucket_keys"] == [email_only_key]
    assert seen["cleared_key"] == email_only_key
    spoofed_key = main._rate_limit_bucket_key("login_ip_email", "10.0.0.99\x00user@example.com")
    assert spoofed_key not in seen["bucket_keys"]

    # Opt-in mode (ENABLE_IP_RATE_LIMIT=True): FastAPI injects Request.client.host and ignores XFF.
    monkeypatch.setattr(main, "ENABLE_IP_RATE_LIMIT", True)
    response_ip = TestClient(main.app).post(
        "/login",
        json={"email": "user@example.com", "password": "good-pw"},
        headers={"X-Forwarded-For": "10.0.0.99"},
    )
    assert response_ip.status_code == 200
    expected_ip = "testclient"
    expected_ip_email = main._rate_limit_bucket_key("login_ip_email", f"{expected_ip}\x00user@example.com")
    expected_ip_only = main._rate_limit_bucket_key("login_ip", expected_ip)
    assert seen["bucket_keys"] == [expected_ip_email, expected_ip_only]
    assert seen["cleared_key"] == expected_ip_email
    assert spoofed_key not in seen["bucket_keys"]


def test_default_proxy_safe_mode_prevents_shared_ip_lockout(monkeypatch):
    assert main.ENABLE_IP_RATE_LIMIT is False
    store = _FakeRateLimitStore()
    monkeypatch.setattr(main, "_check_rate_limits", store.check)
    monkeypatch.setattr(main, "_record_rate_limit_failure", store.record)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", store.clear)
    monkeypatch.setattr(main, "verify_password", lambda pw, _h: pw == "good-pw")

    cur = MagicMock()
    cur.fetchone.return_value = (11, "User", "stored-hash", True, 0)
    conn = MagicMock()
    shared_proxy_req = _fake_request("100.64.0.1")

    # 35 failures across distinct accounts on the same proxy IP must NOT create a login_ip lock.
    for idx in range(35):
        with pytest.raises(HTTPException) as err:
            main.login(main.LoginRequest(email=f"other{idx}@example.com", password="wrong"), (conn, cur), shared_proxy_req)
        assert err.value.status_code == 401
    assert all(row["bucket_type"] == "login_ip_email" for row in store.rows.values())

    # Unrelated user on that same proxy IP still signs in cleanly.
    ok = main.login(main.LoginRequest(email="innocent@example.com", password="good-pw"), (conn, cur), shared_proxy_req)
    assert ok["status"] == "success"

    # Per-email limit still locks the targeted email after 10 failures.
    for _ in range(9):
        with pytest.raises(HTTPException) as err:
            main.login(main.LoginRequest(email="target@example.com", password="wrong"), (conn, cur), shared_proxy_req)
        assert err.value.status_code == 401
    with pytest.raises(HTTPException) as lock_err:
        main.login(main.LoginRequest(email="target@example.com", password="wrong"), (conn, cur), shared_proxy_req)
    assert lock_err.value.status_code == 429
    assert int(lock_err.value.headers["Retry-After"]) >= 1


def test_delete_account_rate_limit_locks_after_repeated_wrong_passwords(monkeypatch):
    store = _FakeRateLimitStore()
    monkeypatch.setattr(main, "_check_rate_limits", store.check)
    monkeypatch.setattr(main, "_record_rate_limit_failure", store.record)
    monkeypatch.setattr(main, "verify_password", lambda _pw, _h: False)

    cur = MagicMock()
    cur.fetchone.return_value = ("stored-hash",)
    conn = MagicMock()

    for _ in range(9):
        with pytest.raises(HTTPException) as err:
            main.delete_account(main.DeleteAccountRequest(password="wrong"), user_id=99, db=(conn, cur))
        assert err.value.status_code == 403
    with pytest.raises(HTTPException) as lock_err:
        main.delete_account(main.DeleteAccountRequest(password="wrong"), user_id=99, db=(conn, cur))
    assert lock_err.value.status_code == 429
    assert int(lock_err.value.headers["Retry-After"]) >= 1


def test_signup_and_login_do_not_log_raw_email_addresses(monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="expense_api")
    email = "private-person@example.com"

    signup_conn, signup_cur = MagicMock(), MagicMock()
    signup_cur.fetchone.return_value = (42,)
    monkeypatch.setattr(main, "hash_password", lambda _pw: "hashed-pw")
    main.signup(main.SignupRequest(name="Private User", email=email, password="long-password"), (signup_conn, signup_cur))

    login_conn, login_cur = MagicMock(), MagicMock()
    login_cur.fetchone.return_value = (42, "Private User", "hashed-pw", True, 0)
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, "_clear_rate_limit_bucket", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, "verify_password", lambda _pw, _h: True)
    main.login(main.LoginRequest(email=email, password="long-password"), (login_conn, login_cur), _fake_request("203.0.113.1"))

    assert email not in caplog.text
    assert "user_id=42" in caplog.text


def test_rate_limit_cleanup_failure_does_not_rollback_or_return_503(caplog):
    conn = MagicMock()
    upsert_cur = MagicMock()
    upsert_cur.fetchone.return_value = (1, None)
    cleanup_cur = MagicMock()
    cleanup_cur.execute.side_effect = RuntimeError("cleanup contention")
    conn.cursor.return_value.__enter__.side_effect = [upsert_cur, cleanup_cur]
    now = datetime.now(timezone.utc)

    main._record_rate_limit_failure(
        conn,
        [(main._rate_limit_bucket_key("login_ip", "203.0.113.99"), "login_ip", 30)],
        now,
        "Locked",
        "Unavailable",
    )

    assert "SKIP LOCKED" in cleanup_cur.execute.call_args.args[0]
    assert conn.commit.call_count == 1
    conn.rollback.assert_called_once()
    assert "cleanup skipped" in caplog.text
