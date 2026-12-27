"""Odoo accounts: deactivating one user closes that user's account and no other."""
from unittest.mock import AsyncMock, MagicMock

import pytest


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
def keycloak(monkeypatch):
    import keycloak_client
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


def test_a_new_user_gets_no_odoo_account(client, auth_headers, monkeypatch):
    """Odoo makes it at the first sign-in, if the roles allow it (DEF-066)."""
    import provisioning
    import keycloak_client
    monkeypatch.setattr(keycloak_client, "create_user", AsyncMock(return_value="kc-10"))
    monkeypatch.setattr(keycloak_client, "assign_roles", AsyncMock())
    monkeypatch.setattr(provisioning, "_openmrs_provision", AsyncMock(return_value="omrs-1"))
    monkeypatch.setattr(provisioning, "_openelis_provision", AsyncMock(return_value="oe-1"))
    odoo = MagicMock()
    monkeypatch.setattr(provisioning.xmlrpc.client, "ServerProxy", odoo)
    r = client.post("/api/identity/users", headers=auth_headers, json={
        "username": "lab.tech", "email": "lab@example.org", "first_name": "Lab", "last_name": "Tech",
        "roles": ["lab-tech"], "temporary_password": "x"})
    assert r.status_code == 201
    assert r.json()["provisioned"] == {"openmrs": "omrs-1", "openelis": "oe-1"}
    odoo.assert_not_called()
