"""
The "Identity" page of the dashboard, the API behind it and what they ask of Keycloak (DEF-073).

The page runs for real, in Node, with a pretend document. Keycloak is mocked at the HTTP boundary.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import respx

PAGE = Path(__file__).parents[3] / "services/admin/static/index.html"
KEYCLOAK = "http://keycloak.test/admin/realms/openhis"

DOCUMENT = """
const sent = [], toasts = [], elements = {};
const element = (value = '') => ({ value, style: {}, classList: { toggle() {} }, set textContent(t) {
  this.innerHTML = t; if (this.id === 'toast') toasts.push(t); }, innerHTML: '' });
elements.toast = Object.assign(element(), { id: 'toast' });
elements.content = Object.defineProperty(element(), 'innerHTML', { get() { return this.html; }, set(html) {
  this.html = html;
  for (const [, tag] of html.matchAll(/<([^>]* id="[^>]*)>/g))
    elements[/ id="([^"]*)"/.exec(tag)[1]] = element((/ value="([^"]*)"/.exec(tag) || [])[1]);
} });
globalThis.document = { getElementById: (id) => elements[id] ?? null, createElement: () => element(),
  querySelectorAll: () => [] };
globalThis.openhisSession = { ready: new Promise(() => {}), renew: async () => {} };
globalThis.setInterval = () => {};
globalThis.fetch = async (url, { method, body }) => {
  sent.push({ url, method, body: JSON.parse(body) });
  return { ok: true, status: 201, json: async () => ({ id: 'kc-new', status: 'created' }) };
};
const fill = (values) => { for (const [id, value] of Object.entries(values)) elements[id].value = value; };
"""

FILLED = {"id-user": "jsmith", "id-email": "j.smith@example.org", "id-fn": "Jane", "id-ln": "Smith",
          "id-role": "clinician"}


@pytest.fixture()
def page():
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    script = re.findall(r"<script>(.*?)</script>", PAGE.read_text(), re.S)[-1]

    def run(scenario: str) -> dict:
        body = (f"{DOCUMENT}\n{script}\n(async () => {{ _kc = {{ token: 't' }}; renderIdentity(); {scenario};"
                "console.log(JSON.stringify({ sent, toasts, shown: elements['id-created']?.innerHTML,"
                " html: elements.content.html })); })();")
        done = subprocess.run(["node", "-e", body], capture_output=True, text=True, timeout=20)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    return run


@pytest.fixture()
def keycloak(monkeypatch):
    import keycloak_client
    import provisioning
    from unittest.mock import AsyncMock
    monkeypatch.setattr(keycloak_client, "KC_ADMIN_URL", KEYCLOAK)
    monkeypatch.setattr(keycloak_client, "_admin_token", AsyncMock(return_value="t"))
    monkeypatch.setattr(provisioning, "deprovision_user", AsyncMock())
    with respx.mock(assert_all_called=False) as mock:
        yield mock


# ── Create ──────────────────────────────────────────────────────────────────

def test_the_api_accepts_what_the_page_sends(page, client, auth_headers, keycloak):
    out = page(f"fill({json.dumps(FILLED)}); await provisionUser()")
    [request] = out["sent"]
    created = keycloak.post(f"{KEYCLOAK}/users").respond(201, headers={"Location": f"{KEYCLOAK}/users/kc-new"})
    keycloak.get(f"{KEYCLOAK}/roles/clinician").respond(json={"id": "r", "name": "clinician"})
    given = keycloak.post(f"{KEYCLOAK}/users/kc-new/role-mappings/realm").respond(204)

    answer = client.post(request["url"].removeprefix("/admin"), json=request["body"], headers=auth_headers)

    assert answer.status_code == 201, answer.text
    user = json.loads(created.calls.last.request.content)
    assert (user["username"], user["email"], user["firstName"], user["lastName"]) == (
        "jsmith", "j.smith@example.org", "Jane", "Smith")
    [password] = user["credentials"]
    assert password["temporary"] is True and len(password["value"]) == 12
    assert password["value"] in out["shown"], "the administrator must be able to pass the password on"
    assert [role["name"] for role in json.loads(given.calls.last.request.content)] == ["clinician"]


def test_each_user_gets_another_password(page):
    again = f"fill({json.dumps(FILLED)}); await provisionUser();"
    first, second = page(again * 2)["sent"]
    assert first["body"]["temporary_password"] != second["body"]["temporary_password"]


@pytest.mark.parametrize("missing", ["id-user", "id-email", "id-fn", "id-ln", "id-pw"])
def test_an_incomplete_form_is_not_sent(page, missing):
    out = page(f"fill({json.dumps({**FILLED, missing: ' '})}); await provisionUser()")
    assert out["sent"] == [] and out["toasts"]


@pytest.mark.parametrize("status,refusal,shown", [
    (409, {"errorMessage": "User exists with same username"}, "User exists with same username"),
    (400, {"field": "email", "errorMessage": "error-invalid-email", "params": ["email", "x"]},
     "email: error-invalid-email"),
])
def test_a_refusal_of_keycloak_says_why(client, auth_headers, keycloak, status, refusal, shown):
    keycloak.post(f"{KEYCLOAK}/users").respond(status, json=refusal)
    answer = client.post("/api/identity/users", headers=auth_headers, json={
        "username": "jsmith", "email": "x", "first_name": "Jane", "last_name": "Smith",
        "roles": ["clinician"], "temporary_password": "x"})
    assert (answer.status_code, answer.json()["detail"]) == (status, shown)


def test_a_password_is_required(client, auth_headers, keycloak):
    """Keycloak fails with a 500 on an empty one."""
    answer = client.post("/api/identity/users", headers=auth_headers, json={
        "username": "jsmith", "email": "j@example.org", "first_name": "Jane", "last_name": "Smith",
        "roles": ["clinician"], "temporary_password": ""})
    assert answer.status_code == 422


# ── Look up and deactivate ──────────────────────────────────────────────────

def test_the_roles_of_a_user_are_shown(client, auth_headers, keycloak):
    keycloak.get(f"{KEYCLOAK}/users/kc-1").respond(json={"id": "kc-1", "username": "jsmith"})
    keycloak.get(f"{KEYCLOAK}/users/kc-1/role-mappings/realm").respond(
        json=[{"name": "default-roles-openhis"}, {"name": "clinician"}])
    assert client.get("/api/identity/users/kc-1", headers=auth_headers).json()["roles"] == ["clinician"]


@pytest.fixture
def jsmith(keycloak):
    keycloak.get(f"{KEYCLOAK}/users/kc-1").respond(json={"id": "kc-1", "username": "jsmith"})
    keycloak.get(f"{KEYCLOAK}/users/kc-1/role-mappings/realm").respond(json=[])


def test_deactivating_a_user_ends_the_sessions(client, auth_headers, keycloak, jsmith, bus):
    keycloak.put(f"{KEYCLOAK}/users/kc-1").respond(204)
    logout = keycloak.post(f"{KEYCLOAK}/users/kc-1/logout").respond(204)
    assert client.delete("/api/identity/users/kc-1", headers=auth_headers).status_code == 200
    assert logout.called


def test_a_session_that_stays_open_is_reported(client, auth_headers, keycloak, jsmith):
    keycloak.put(f"{KEYCLOAK}/users/kc-1").respond(204)
    keycloak.post(f"{KEYCLOAK}/users/kc-1/logout").mock(return_value=httpx.Response(500))
    assert client.delete("/api/identity/users/kc-1", headers=auth_headers).status_code == 503


def test_the_link_to_the_keycloak_console(page):
    [link] = re.findall(r'href="([^"]*console[^"]*)"', page("0")["html"])
    assert link.startswith("/keycloak/admin/")
