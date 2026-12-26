"""Deactivating one user must archive that user's Odoo account and no other."""
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def odoo(monkeypatch):
    """Odoo XML-RPC endpoint holding three users."""
    import provisioning
    users = {2: "admin", 7: "dr.house", 8: "nurse.joy"}
    archived: list[int] = []

    def execute_kw(db, uid, password, model, method, args):
        assert model == "res.users"
        if method == "search":
            logins = [value for field, op, value in args[0] if field == "login" and op == "="]
            return [i for i, login in users.items() if not logins or login in logins]
        if method == "write":
            assert args[1] == {"active": False}
            archived.extend(args[0])
            return True
        raise AssertionError(method)

    proxy = MagicMock()
    proxy.authenticate.return_value = 2
    proxy.execute_kw.side_effect = execute_kw
    monkeypatch.setattr(provisioning.xmlrpc.client, "ServerProxy", lambda url: proxy)
    return archived


@pytest.fixture
def keycloak(monkeypatch):
    import keycloak_client
    monkeypatch.setattr(keycloak_client, "disable_user", AsyncMock())
    monkeypatch.setattr(keycloak_client, "get_user",
                        AsyncMock(return_value={"id": "kc-7", "username": "dr.house"}))
    return keycloak_client


def test_only_the_deactivated_user_is_archived(client, auth_headers, odoo, keycloak):
    r = client.delete("/api/identity/users/kc-7", headers=auth_headers)
    assert r.status_code == 200
    assert odoo == [7]


def test_nobody_is_archived_when_the_username_is_unknown(client, auth_headers, odoo, keycloak):
    keycloak.get_user.return_value = None
    r = client.delete("/api/identity/users/kc-7", headers=auth_headers)
    assert r.status_code == 200
    keycloak.disable_user.assert_awaited_once_with("kc-7")
    assert odoo == []
