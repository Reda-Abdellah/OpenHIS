"""Accounts in the applications: a new user gets none, a deactivated one loses the Odoo one."""
from unittest.mock import AsyncMock, MagicMock

import pytest
import respx


@pytest.fixture
def odoo(monkeypatch):
    """Odoo XML-RPC endpoint: the platform's own account, then two made by the Keycloak sign-in."""
    import provisioning
    users = {2: False, 7: "kc-7", 8: "kc-8"}
    proxy = MagicMock(archived=[])

    def execute_kw(db, uid, password, model, method, args):
        assert model == "res.users"
        if method == "search":
            asked = [value for field, op, value in args[0] if field == "oauth_uid" and op == "="]
            return [i for i, oauth_uid in users.items() if not asked or oauth_uid in asked]
        if method == "write":
            assert args[1] == {"active": False}
            proxy.archived.extend(args[0])
            return True
        raise AssertionError(method)

    proxy.authenticate.return_value = 2
    proxy.execute_kw.side_effect = execute_kw
    monkeypatch.setattr(provisioning.xmlrpc.client, "ServerProxy", lambda url: proxy)
    return proxy


@pytest.fixture(autouse=True)
def keycloak(monkeypatch, bus):
    import keycloak_client
    monkeypatch.setattr(keycloak_client, "get_user", AsyncMock(return_value={"username": "alice"}))
    monkeypatch.setattr(keycloak_client, "disable_user", AsyncMock())
    return keycloak_client


def test_only_the_deactivated_user_is_archived(client, auth_headers, odoo):
    assert client.delete("/api/identity/users/kc-7", headers=auth_headers).status_code == 200
    assert odoo.archived == [7]


def test_nobody_is_archived_when_the_user_never_entered_odoo(client, auth_headers, odoo, keycloak):
    assert client.delete("/api/identity/users/kc-9", headers=auth_headers).status_code == 200
    keycloak.disable_user.assert_awaited_once_with("kc-9")
    assert odoo.archived == []


def test_a_refused_password_is_reported(client, auth_headers, odoo, caplog):
    """The admin service had no password for Odoo, and said nothing (DEF-066)."""
    odoo.authenticate.return_value = False
    assert client.delete("/api/identity/users/kc-7", headers=auth_headers).status_code == 200
    assert "ODOO_ADMIN_PASS" in caplog.text


def test_a_new_user_is_made_in_keycloak_only(client, auth_headers, monkeypatch):
    """The applications make the account at the first sign-in, with its rights (DEF-066, DEF-074)."""
    import provisioning
    import keycloak_client
    monkeypatch.setattr(keycloak_client, "create_user", AsyncMock(return_value="kc-10"))
    monkeypatch.setattr(keycloak_client, "assign_roles", AsyncMock())
    odoo = MagicMock()
    monkeypatch.setattr(provisioning.xmlrpc.client, "ServerProxy", odoo)
    with respx.mock:  # any HTTP call fails
        r = client.post("/api/identity/users", headers=auth_headers, json={
            "username": "lab.tech", "email": "lab@example.org", "first_name": "Lab", "last_name": "Tech",
            "roles": ["lab-tech"], "temporary_password": "x"})
    assert (r.status_code, r.json()) == (201, {"id": "kc-10", "status": "created"})
    odoo.assert_not_called()
