from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

import main


def _request(password="correct horse battery staple"):
    return main.DeleteAccountRequest(password=password)


def test_account_deletion_rejects_an_incorrect_password_without_deleting_data(monkeypatch):
    conn = MagicMock()
    cursor = MagicMock()
    cursor.fetchone.return_value = ("stored-bcrypt-hash",)
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, "_record_rate_limit_failure", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, "verify_password", lambda _plain, _stored: False)

    with pytest.raises(HTTPException) as error:
        main.delete_account(_request("wrong password"), user_id=73, db=(conn, cursor))

    assert error.value.status_code == 403
    assert error.value.detail == "Password confirmation failed"
    assert "FOR UPDATE" in cursor.execute.call_args_list[0].args[0]
    assert not any(
        str(call.args[0]).lstrip().upper().startswith("DELETE")
        for call in cursor.execute.call_args_list
    )
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_account_deletion_checks_password_before_deleting_all_user_data(monkeypatch):
    conn = MagicMock()
    cursor = MagicMock()
    cursor.fetchone.return_value = ("stored-bcrypt-hash",)
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        main,
        "verify_password",
        lambda plain, stored: (
            plain == "correct horse battery staple"
            and stored == "stored-bcrypt-hash"
        ),
    )

    response = main.delete_account(_request(), user_id=73, db=(conn, cursor))

    statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
    assert "SELECT password_hash" in statements[0]
    assert any("DELETE FROM user_statement_coverage" in sql for sql in statements)
    assert any("DELETE FROM transactions" in sql for sql in statements)
    assert any("DELETE FROM users" in sql for sql in statements)
    assert response == {"message": "Account deleted successfully"}
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_account_deletion_rejects_a_missing_or_inactive_account(monkeypatch):
    conn = MagicMock()
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    monkeypatch.setattr(main, "_check_rate_limits", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        main,
        "verify_password",
        lambda *_args: pytest.fail("Password verification must not run without an active account"),
    )

    with pytest.raises(HTTPException) as error:
        main.delete_account(_request(), user_id=73, db=(conn, cursor))

    assert error.value.status_code == 401
    assert not any(
        str(call.args[0]).lstrip().upper().startswith("DELETE")
        for call in cursor.execute.call_args_list
    )
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
