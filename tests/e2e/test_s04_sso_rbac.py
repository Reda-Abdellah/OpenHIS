"""
Scenario 4 — Single Sign-On & Role-Based Access Control

Mirrors SCENARIO 4 in docs/verification_and_validation/v-and-v-scenario.md.

Setup: the conftest auto-provisions three service-account clients
  - `e2e-test-sa`    — all roles (admin/clinician/radiologist/lab-tech/...)
  - `e2e-noauth-sa`  — default roles only (no admin/clinician/etc.)
  - `e2e-patient-sa` — `patient` role only (for clinical-gate 403 tests)

Covers:
  ✅ S4.1 — admin_token carries every expected realm role
  ✅ S4.2 — admin_token is accepted by MPI /patients (role-gated endpoint)
  ✅ S4.3 — no-role token is rejected with 401/403 on a role-gated endpoint
  ✅ S4.4 — no token at all returns 401 everywhere
  ✅ S4.5 — malformed bearer returns 401 (not 200, not 500)
  ✅ S4.6 — Keycloak OIDC discovery document is reachable from the portal
  ✅ S4.7 — /orthanc/ njs gate: no token → 401 (fail closed)
  ✅ S4.8 — /orthanc/ njs gate: admin token → 200 (admin passes every guard)
  ✅ S4.9 — /orthanc/ njs gate: patient-role token → 403 (wrong role)
  ✅ S4.10 — machine-only laboratory FHIR routes: 403 from outside the containers
  ✅ S4.11 — sign-in returns to the public address, and to no other
  ✅ S4.12 — OpenMRS sign-in on the public address
  ✅ S4.13 — OpenELIS sign-in on the public address
  ✅ S4.14 — plain HTTP goes to the https:// address
  ✅ S4.15 — Odoo rights follow the Keycloak roles; without one, no access
  ✅ S4.16 — losing the role closes the Odoo account
  ✅ S4.17 — nobody creates an Odoo account without Keycloak
  ✅ S4.18 — deactivating a user in the admin dashboard closes the Odoo account
  ✅ S4.19 — life of a user made in the admin dashboard
  ✅ S4.20 — OpenELIS rights follow the Keycloak roles
  ✅ S4.21 — other roles do not enter OpenELIS
  ✅ S4.22 — OpenMRS rights follow the Keycloak roles
  ✅ S4.23 — a role taken away is lost at the next OpenMRS sign-in
  ✅ S4.24 — deactivating a user ends the OpenMRS and OpenELIS sessions
  ✅ S4.29 — only the AI controller can ask Docker for a container
  ✅ S4.31 — no log says which patient was searched
  ✅ S4.32 — the pages of Odoo have all that they call: history, printing, files, live messages (DEF-135)
"""
import html
import random
import re
import socket
import ssl
import string
import subprocess
import time
import uuid
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path

import pytest
import httpx

from .conftest import REALM, _master_admin_token, env_secret, needs_route, new_openmrs_patient


pytestmark = pytest.mark.e2e


PORTAL = "http://localhost"


def _decode_claims(jwt: str) -> dict:
    import base64, json
    body = jwt.split(".")[1]
    body += "=" * (-len(body) % 4)
    return json.loads(base64.urlsafe_b64decode(body.encode()))


class TestS4_TokenShape:

    def test_s4_1_admin_token_carries_expected_roles(self, admin_token):
        claims = _decode_claims(admin_token)
        roles = set(claims.get("roles", [])) | set(claims.get("realm_access", {}).get("roles", []))
        required = {"admin", "clinician", "radiologist", "lab-tech", "internal-sync"}
        missing = required - roles
        assert not missing, f"admin token missing roles {missing}; got {roles}"
        # Audience must include openhis-platform for service-side validators.
        aud = claims.get("aud", [])
        if isinstance(aud, str):
            aud = [aud]
        assert "openhis-platform" in aud, f"missing openhis-platform audience: {aud}"


class TestS4_AuthorizationOutcomes:

    def test_s4_2_admin_token_passes_mpi(self, mpi_api):
        r = mpi_api.get("/patients")
        assert r.status_code == 200

    def test_s4_3_no_role_token_forbidden_on_mpi(self, noauth_token):
        r = httpx.get(
            f"{PORTAL}/mpi/api/patients",
            headers={"Authorization": f"Bearer {noauth_token}"},
            timeout=10,
        )
        # 401 (auth failed due to missing claim/audience) or 403 (authed but
        # unauthorised) are both valid fail-closed outcomes. 200 is a fail-open
        # bug (previous OBJ 1.2); 500 would be a regression.
        assert r.status_code in (401, 403), r.text
        # Critical: must NOT succeed.
        assert r.status_code != 200

    def test_s4_4_missing_token_is_401(self):
        r = httpx.get(f"{PORTAL}/mpi/api/patients", timeout=5)
        assert r.status_code == 401

    def test_s4_5_malformed_token_is_401(self):
        r = httpx.get(
            f"{PORTAL}/mpi/api/patients",
            headers={"Authorization": "Bearer not.a.real.jwt"},
            timeout=5,
        )
        assert r.status_code == 401


class TestS4_OrthancGate:
    """
    The nginx njs guard (`auth_request /_auth/radiologist` →
    infra/nginx/njs/jwt-auth.js) is the ONLY auth layer in front of the
    Orthanc DICOM store — regression-test its three outcomes directly.
    """

    @pytest.fixture
    def orthanc_route(self):
        needs_route("/orthanc/system")

    def test_s4_7_orthanc_no_token_is_401(self, orthanc_route):
        r = httpx.get(f"{PORTAL}/orthanc/system", timeout=5)
        assert r.status_code == 401, (
            f"tokenless /orthanc/system returned {r.status_code} — "
            "the njs radiologist gate is not enforcing auth"
        )

    def test_s4_8_orthanc_admin_token_is_200(self, orthanc_route, admin_token):
        r = httpx.get(
            f"{PORTAL}/orthanc/system",
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=10,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert "Version" in body, f"unexpected /orthanc/system body: {body}"

    def test_s4_9_orthanc_patient_role_token_is_403(self, orthanc_route, patient_token):
        claims = _decode_claims(patient_token)
        roles = set(claims.get("roles", [])) | set(
            claims.get("realm_access", {}).get("roles", [])
        )
        if roles & {"admin", "clinician", "radiologist"}:
            pytest.skip(
                f"e2e-patient-sa token unexpectedly carries gate-passing "
                f"roles {roles} — cannot assert 403"
            )
        r = httpx.get(
            f"{PORTAL}/orthanc/system",
            headers={"Authorization": f"Bearer {patient_token}"},
            timeout=10,
        )
        # Valid signature + wrong role must be 403 (not 401, never 200).
        assert r.status_code == 403, (
            f"patient-role token got {r.status_code} on /orthanc/system; "
            "expected 403 from the radiologist gate"
        )

    @pytest.mark.parametrize("route", ["oe-fhir-store/fhir", "openelis-fhir"])
    def test_s4_10_machine_only_fhir_routes_are_403(self, route):
        # The host reaches nginx from the address Docker also gives to IPv6 clients.
        r = httpx.get(f"{PORTAL}/{route}/metadata", timeout=10)
        assert r.status_code == 403, f"/{route}/ answered {r.status_code} without a token"


class TestS4_KeycloakDiscovery:

    def test_s4_6_openid_configuration_reachable(self):
        r = httpx.get(
            f"{PORTAL}/keycloak/realms/openhis/.well-known/openid-configuration",
            timeout=5,
        )
        assert r.status_code == 200
        body = r.json()
        assert body["issuer"].endswith("/realms/openhis")
        assert body["token_endpoint"].endswith("/protocol/openid-connect/token")


# ── Sign-in on the public address (DEF-047) ──────────────────────────────────

PUBLIC_URL = env_secret("OPENHIS_PUBLIC_URL", "http://localhost")
HOST = PUBLIC_URL.partition("://")[2]


@pytest.fixture
def browser(monkeypatch):
    """HTTP client that opens the public address like a browser on another computer.

    The name may only be known to the hospital's network: here it is this server.
    """
    resolve = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args, **kwargs: resolve(
        "127.0.0.1" if host == HOST else host, *args, **kwargs))
    trusted = ssl.create_default_context()
    certificate = Path(__file__).parents[2] / "infra/ssl/tls.crt"
    if certificate.exists():
        trusted.load_verify_locations(certificate)
    # Browsers send "Secure" cookies to http://localhost too; Python does not.
    monkeypatch.setattr(DefaultCookiePolicy, "return_ok_secure", lambda *_: True)
    with httpx.Client(verify=trusted, follow_redirects=True, timeout=30) as client:
        yield client


def _sign_in(browser: httpx.Client, start: str, username: str = "admin",
             password: str = env_secret("ADMIN_PASS", "admin123")) -> httpx.Response:
    """Follow *start* to the login page, sign in, return where it ends."""
    as_browser = {"Accept": "text/html"}    # OpenMRS answers other clients with JSON errors
    page = browser.get(f"{PUBLIC_URL}{start}", headers=as_browser)
    assert str(page.url).startswith(f"{PUBLIC_URL}/keycloak/"), page.url
    assert page.status_code == 200, "Keycloak refuses the return address"
    form = re.search(r'id="kc-form-login"[^>]*action="([^"]+)"', page.text)
    assert form, "no login form"
    done = browser.post(html.unescape(form[1]), headers=as_browser, data={
        "username": username, "password": password})
    if "kc-form-login" in done.text:
        pytest.skip("ADMIN_PASS is no longer the password of the admin user")
    return done


def merge_in_openmrs(browser, kept: dict, gone: dict) -> None:
    """Merge a patient into another one, with the page of OpenMRS for it."""
    def number(patient: dict) -> int:       # the page knows no uuid
        return httpx.get(f"{PORTAL}/openmrs/ws/rest/v1/patient/{patient['uuid']}", timeout=30,
                         params={"v": "custom:(patientId)"}, headers=patient["headers"]).json()["patientId"]

    _sign_in(browser, "/openmrs/oauth2login")
    page = f"{PUBLIC_URL}/openmrs/admin/patients/mergePatients.form"
    browser.get(page)
    token = re.search("masterTokenValue = '(.+?)'", browser.get(
        f"{PUBLIC_URL}/openmrs/csrfguard", headers={"Referer": page}).text)[1]
    browser.post(page, headers={"Referer": page}, data={
        "preferred": number(kept), "nonPreferred": number(gone), "redirectURL": "", "OWASP-CSRFTOKEN": token})
    assert httpx.get(f"{PORTAL}/openmrs/ws/fhir2/R4/Patient/{gone['uuid']}", timeout=30,
                     headers=gone["headers"]).status_code == 410, "not merged"


class TestS4_PublicAddress:

    @pytest.mark.parametrize("back,expected", [
        (f"{PUBLIC_URL}/admin/", 200),
        ("https://elsewhere.example.org/admin/", 400),
        (f"{PUBLIC_URL}.example.org/admin/", 400),
    ])
    def test_s4_11_sign_in_returns_to_the_public_address_only(
            self, browser, back, expected):
        r = browser.get(f"{PUBLIC_URL}/keycloak/realms/openhis/protocol/openid-connect/auth", params={
            "client_id": "openhis-spa", "response_type": "code", "scope": "openid",
            "redirect_uri": back, "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256"})
        assert r.status_code == expected, f"{back}: {r.status_code}"

    def test_s4_12_openmrs_sign_in(self, browser):
        needs_route("/openmrs/health/started")
        _sign_in(browser, "/openmrs/oauth2login")
        session = browser.get(f"{PUBLIC_URL}/openmrs/ws/rest/v1/session").json()
        assert session["authenticated"] is True

    def test_s4_13_openelis_sign_in(self, browser):
        needs_route("/OpenELIS-Global/LoginPage")
        done = _sign_in(browser, f"/OpenELIS-Global/oauth2/authorization/{HOST}")
        assert str(done.url).startswith(f"{PUBLIC_URL}/OpenELIS-Global/"), done.url
        session = browser.get(f"{PUBLIC_URL}/OpenELIS-Global/session").json()
        assert session["authenticated"] is True

    @pytest.mark.skipif(PUBLIC_URL == "http://localhost", reason="this site has no https:// address")
    def test_s4_14_plain_http_goes_to_https(self, browser):
        r = browser.get(f"http://{HOST}/admin/?a=1", follow_redirects=False)
        assert r.status_code == 301
        assert r.headers["location"] == f"{PUBLIC_URL}/admin/?a=1"


# ── Odoo (DEF-066) ───────────────────────────────────────────────────────────

class Staff:
    """Keycloak accounts made for one test."""
    password = "E2e-pass-1234"

    def __init__(self) -> None:
        self.api = httpx.Client(base_url=f"{PORTAL}/keycloak/admin/realms/{REALM}/", timeout=10,
                                headers={"Authorization": f"Bearer {_master_admin_token()}"})
        self.ids: dict[str, str] = {}

    def add(self, *roles: str) -> str:
        name = f"e2e-{uuid.uuid4().hex[:10]}"
        created = self.api.post("users", json={
            "username": name, "email": f"{name}@example.org", "firstName": "E2E", "lastName": "Staff",
            "enabled": True, "emailVerified": True,
            "credentials": [{"type": "password", "value": self.password}]})
        created.raise_for_status()
        self.ids[name] = created.headers["location"].rpartition("/")[2]
        self.roles("POST", name, *roles)
        return name

    def roles(self, method: str, name: str, *roles: str) -> None:
        """Give ("POST") or take away ("DELETE") roles."""
        self.api.request(method, f"users/{self.ids[name]}/role-mappings/realm", json=[
            self.api.get(f"roles/{role}").json() for role in roles]).raise_for_status()


@pytest.fixture
def staff():
    accounts = Staff()
    yield accounts
    for user_id in accounts.ids.values():
        accounts.api.delete(f"users/{user_id}")


class TestS4_OdooAccess:

    @pytest.fixture(autouse=True)
    def _odoo(self):
        needs_route("/web/login")

    def _enter(self, browser: httpx.Client, name: str) -> httpx.Response:
        """Sign in to Odoo with the Keycloak button of its login page."""
        browser.cookies.clear()
        page = browser.get(f"{PUBLIC_URL}/web/login").text
        link = re.search(rf'href="{re.escape(PUBLIC_URL)}(/keycloak/[^"]+)"', page)
        assert link, "no Keycloak button on the login page of Odoo"
        return _sign_in(browser, html.unescape(link[1]), name, Staff.password)

    def _call(self, browser: httpx.Client, path: str, **params) -> dict:
        return browser.post(f"{PUBLIC_URL}/web/{path}", json={"jsonrpc": "2.0", "params": params}).json()

    def _groups(self, browser: httpx.Client) -> set[str]:
        """What the signed-in user is in Odoo; empty when nobody is signed in."""
        me = self._call(browser, "session/get_session_info").get("result", {}).get("uid")
        return {group for group in ("base.group_user", "base.group_system", "stock.group_stock_user",
                                    "stock.group_stock_manager")
                if me and self._call(browser, "dataset/call_kw", model="res.users", method="has_group",
                                     args=[[me], group], kwargs={})["result"]}

    @pytest.mark.parametrize("roles,expected", [
        (["admin"], {"base.group_user", "base.group_system", "stock.group_stock_user",
                     "stock.group_stock_manager"}),
        (["pharmacist"], {"base.group_user", "stock.group_stock_user"}),
        (["pharmacist", "clinician"], {"base.group_user", "stock.group_stock_user"}),
        (["clinician"], set()),
        (["patient"], set()),
    ])
    def test_s4_15_rights_follow_the_roles(self, browser, staff, roles, expected):
        done = self._enter(browser, staff.add(*roles))
        assert self._groups(browser) == expected, done.url
        if not expected:
            assert "no access to Odoo" in done.text

    def test_s4_16_losing_the_role_closes_the_account(self, browser, staff):
        name = staff.add("admin")
        self._enter(browser, name)
        open_session = dict(browser.cookies)
        staff.roles("DELETE", name, "admin")
        self._enter(browser, name)
        assert self._groups(browser) == set()
        browser.cookies.clear()
        browser.cookies.update(open_session)
        assert self._groups(browser) == set(), "the session opened before is still valid"
        # and nothing of the administrator is left when the user comes back
        staff.roles("POST", name, "pharmacist")
        self._enter(browser, name)
        assert self._groups(browser) == {"base.group_user", "stock.group_stock_user"}

    def test_s4_17_no_account_without_keycloak(self, browser):
        assert browser.get(f"{PUBLIC_URL}/web/signup").status_code == 404

    def test_s4_18_deactivated_user_is_out(self, browser, staff, admin_api):
        name = staff.add("pharmacist")
        self._enter(browser, name)
        assert self._groups(browser)
        assert admin_api.delete(f"/identity/users/{staff.ids[name]}").status_code == 200
        assert self._groups(browser) == set()

    def test_s4_32_the_pages_of_odoo_have_all_that_they_call(self, browser, staff):
        """DEF-135: outside of /web, Odoo got the page of the portal."""
        self._enter(browser, staff.add("pharmacist"))

        def call(model: str, method: str, *args, **kwargs):
            done = self._call(browser, "dataset/call_kw", model=model, method=method, args=args, kwargs=kwargs)
            assert "result" in done, done
            return done["result"]

        contact = call("res.partner", "search", [], limit=1)[0]
        history = browser.post(f"{PUBLIC_URL}/mail/thread/messages", json={
            "jsonrpc": "2.0", "params": {"thread_model": "res.partner", "thread_id": contact}})
        assert history.status_code == 200 and "messages" in history.json()["result"], history.text[:200]

        kind = call("stock.picking.type", "search", [["code", "=", "outgoing"]], limit=1)[0]
        slip = call("stock.picking", "create", {"picking_type_id": kind, "partner_id": contact})
        printed = browser.get(f"{PUBLIC_URL}/report/pdf/stock.report_deliveryslip/{slip}", timeout=90)
        assert printed.content.startswith(b"%PDF"), printed.headers["content-type"]
        call("stock.picking", "unlink", [slip])

        big = browser.post(f"{PUBLIC_URL}/web/binary/upload_attachment", files={"ufile": ("a.pdf", b"0" * 2**21)})
        assert big.status_code != 413, "1 MB at most (DEF-136)"

        live = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Origin": PUBLIC_URL}
        with browser.stream("GET", f"{PUBLIC_URL}/websocket", headers=live) as answer:
            assert answer.status_code == 101


# ── Users made in the dashboard (DEF-073) ────────────────────────────────────

_DASHBOARD = ("/keycloak/realms/openhis/protocol/openid-connect/auth?client_id=openhis-spa&response_type=code"
              f"&scope=openid&redirect_uri={PUBLIC_URL}/admin/"
              "&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM&code_challenge_method=S256")


def test_s4_19_life_of_a_user_made_in_the_dashboard(browser, staff, admin_api):
    name = f"e2e-{uuid.uuid4().hex[:10]}"
    user = {"username": name, "email": f"{name}@example.org", "first_name": "E2E", "last_name": "Staff",
            "roles": ["clinician"], "temporary_password": "given-by-the-admin"}
    created = admin_api.post("/identity/users", json=user)
    assert created.status_code == 201, created.text
    user_id = staff.ids[name] = created.json()["id"]
    refused = admin_api.post("/identity/users", json=user)
    assert refused.status_code == 409 and "User exists" in refused.text
    assert admin_api.get(f"/identity/users/{user_id}").json()["roles"] == ["clinician"]

    # The first sign-in asks for a password that only the user knows.
    page = _sign_in(browser, _DASHBOARD, name, user["temporary_password"])
    form = re.search(r'id="kc-passwd-update-form"[^>]*action="([^"]+)"', page.text)
    assert form, page.url
    done = browser.post(html.unescape(form[1]), data={
        "password-new": Staff.password, "password-confirm": Staff.password})
    assert str(done.url).startswith(f"{PUBLIC_URL}/admin/"), done.url
    assert len(staff.api.get(f"users/{user_id}/sessions").json()) == 1

    assert admin_api.delete(f"/identity/users/{user_id}").status_code == 200
    assert staff.api.get(f"users/{user_id}/sessions").json() == []
    assert "kc-form-login" in browser.get(f"{PUBLIC_URL}{_DASHBOARD}").text, "still signed in"


def test_s4_30_keycloak_keeps_a_log_of_the_sign_ins(browser, staff):
    name = staff.add("clinician")
    form = re.search(r'id="kc-form-login"[^>]*action="([^"]+)"', browser.get(f"{PUBLIC_URL}{_DASHBOARD}").text)
    browser.post(html.unescape(form[1]), data={"username": name, "password": "not this one"})
    _sign_in(browser, _DASHBOARD, name, Staff.password)
    log = staff.api.get("events", params={"user": staff.ids[name]}).json()
    assert [e["type"] for e in log] == ["LOGIN", "LOGIN_ERROR"], "an older site: see the upgrade guide"
    assert all(e["ipAddress"] for e in log)
    changes = staff.api.get("admin-events", params={"resourcePath": f"users/{staff.ids[name]}*"}).json()
    assert "CREATE" in {c["operationType"] for c in changes}


# ── Rights in OpenELIS and OpenMRS (DEF-074) ─────────────────────────────────

LAB = {"Reception", "Results", "Validation", "Reports"}


class TestS4_LaboratoryRights:

    @pytest.fixture(autouse=True)
    def _openelis(self):
        needs_route("/OpenELIS-Global/LoginPage")

    def _enter(self, browser: httpx.Client, name: str) -> httpx.Response:
        browser.cookies.clear()
        return _sign_in(browser, f"/OpenELIS-Global/oauth2/authorization/{HOST}", name, Staff.password)

    def _opens(self, browser: httpx.Client, path: str) -> bool:
        r = browser.get(f"{PUBLIC_URL}/OpenELIS-Global/{path}", follow_redirects=False)
        assert r.status_code in (200, 302, 401), f"{path}: {r.status_code}"
        return r.status_code == 200

    @pytest.mark.parametrize("roles,expected,orders,users", [
        (["admin"], LAB | {"Global Administrator", "User Account Administrator"}, True, True),
        (["lab-tech"], LAB, True, False),
        (["clinician"], {"Reports"}, False, False),
        (["clinician", "lab-tech"], LAB, True, False),
    ])
    def test_s4_20_rights_follow_the_roles(self, browser, staff, roles, expected, orders, users):
        self._enter(browser, staff.add(*roles))
        session = browser.get(f"{PUBLIC_URL}/OpenELIS-Global/session").json()
        assert session["authenticated"] is True
        assert set(session["roles"]) >= expected
        assert "admin" in roles or set(session["roles"]) == expected
        assert set(session["userLabRolesMap"]["AllLabUnits"]) == expected & LAB
        assert self._opens(browser, "rest/SamplePatientEntry") is orders
        assert self._opens(browser, "rest/UnifiedSystemUserMenu") is users

    @pytest.mark.parametrize("role", ["patient", "pharmacist", "radiologist"])
    def test_s4_21_others_do_not_enter(self, browser, staff, role):
        """OpenELIS shows every patient to whoever is signed in, whatever the rights."""
        done = self._enter(browser, staff.add(role))
        assert "no module(s) assigned" in done.text, done.url
        assert browser.get(f"{PUBLIC_URL}/OpenELIS-Global/session").json()["authenticated"] is False
        for path in ("rest/patient-search-results?lastName=a", "fhir/Patient", "fhir/Observation"):
            assert not self._opens(browser, path), path


class TestS4_MedicalRecordRights:

    @pytest.fixture(autouse=True)
    def _openmrs(self):
        needs_route("/openmrs/health/started")

    def _enter(self, browser: httpx.Client, name: str) -> tuple[set[str], int, int]:
        """Sign in; return the OpenMRS roles, then the answers to a search for
        patients and to a request for administrators."""
        browser.cookies.clear()
        done = _sign_in(browser, "/openmrs/oauth2login", name, Staff.password)
        assert str(done.url) == f"{PUBLIC_URL}/openmrs/spa/home"
        api = f"{PUBLIC_URL}/openmrs/ws/rest/v1"
        roles = browser.get(f"{api}/session").json()["user"]["roles"]
        return ({role["display"] for role in roles},
                browser.get(f"{api}/patient?q=john").status_code,
                browser.get(f"{api}/systeminformation").status_code)

    @pytest.mark.parametrize("role,expected", [
        ("admin", ({"admin"}, 200, 200)),
        ("clinician", ({"clinician"}, 200, 403)),
        ("lab-tech", (set(), 403, 403)),
        ("patient", (set(), 403, 403)),
    ])
    def test_s4_22_rights_follow_the_roles(self, browser, staff, role, expected):
        assert self._enter(browser, staff.add(role)) == expected

    def test_s4_23_a_role_taken_away_is_lost_at_the_next_sign_in(self, browser, staff):
        name = staff.add("admin", "clinician")
        assert self._enter(browser, name) == ({"admin", "clinician"}, 200, 200)
        staff.roles("DELETE", name, "admin")
        assert self._enter(browser, name) == ({"clinician"}, 200, 403)
        staff.roles("DELETE", name, "clinician")
        assert self._enter(browser, name) == (set(), 403, 403)


# ── Deactivated users (DEF-075) ──────────────────────────────────────────────

@pytest.mark.parametrize("needs,start,session", [
    pytest.param("/openmrs/health/started", "/openmrs/oauth2login", "/openmrs/ws/rest/v1/session", id="openmrs"),
    pytest.param("/OpenELIS-Global/LoginPage", f"/OpenELIS-Global/oauth2/authorization/{HOST}",
                 "/OpenELIS-Global/session", id="openelis"),
])
def test_s4_24_a_deactivated_user_is_out(browser, staff, admin_api, needs, start, session):
    needs_route(needs)

    def signed_in(cookies: httpx.Cookies) -> bool:
        browser.cookies = cookies
        answer = browser.get(f"{PUBLIC_URL}{session}")      # OpenELIS: or its login page
        return "json" in answer.headers["content-type"] and answer.json()["authenticated"]

    cookies = {}
    leaver, colleague = staff.add("clinician"), staff.add("clinician")
    for name in (leaver, colleague):
        browser.cookies.clear()
        _sign_in(browser, start, name, Staff.password)
        cookies[name] = httpx.Cookies(browser.cookies)
        assert signed_in(cookies[name])

    assert admin_api.delete(f"/identity/users/{staff.ids[leaver]}").status_code == 200
    deadline = time.monotonic() + 15        # the integration-hub is told by the event bus
    while signed_in(cookies[leaver]) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert not signed_in(cookies[leaver])
    assert signed_in(cookies[colleague])


# ── A patient's account (DEF-088) ────────────────────────────────────────────

@pytest.mark.parametrize("route", [
    "/hl7/api/messages", "/mpi/api/crossref", "/mpi/fhir/Patient?identifier=any",
    "/integration-hub/api/audit", "/admin/api/audit", "/admin/api/platform/profiles",
])
def test_s4_25_a_patient_account_reads_no_staff_data(patient_token, admin_token, route):
    def status(token: str) -> int:
        return httpx.get(f"{PORTAL}{route}", headers={"Authorization": f"Bearer {token}"}, timeout=10).status_code
    assert (status(patient_token), status(admin_token)) == (403, 200)


def test_s4_27_nobody_copies_or_deletes_the_database_of_odoo():
    needs_route("/web/login")
    for path in ("web/database/manager", "web/database/backup", "web//database/selector", "xmlrpc/2/db", "jsonrpc"):
        r = httpx.post(f"{PORTAL}/{path}", data={"master_pwd": "admin", "name": "odoo"},
                       timeout=60, follow_redirects=True)
        assert r.status_code in (404, 405), path


def test_s4_27_the_public_master_password_of_odoo_opens_nothing():
    """Its port answers to the server itself only."""
    needs_route("/web/login")
    try:
        r = httpx.post("http://127.0.0.1:8069/jsonrpc", timeout=60, json={
            "jsonrpc": "2.0", "method": "call",
            "params": {"service": "db", "method": "dump", "args": ["admin", "odoo", "dump"]}})
    except httpx.ConnectError:
        pytest.skip("the port of Odoo is not open on this computer")
    assert "result" not in r.json()
    assert r.json()["error"]["data"]["name"] == "odoo.exceptions.AccessDenied"


@pytest.mark.parametrize("name", ["demo", "portal", "admin"])
def test_s4_28_no_account_of_odoo_has_a_public_password(name):
    needs_route("/web/login")
    r = httpx.post(f"{PORTAL}/web/session/authenticate", timeout=60, json={
        "jsonrpc": "2.0", "method": "call", "params": {"db": "odoo", "login": name, "password": name}})
    assert r.json()["error"]["data"]["name"] == "odoo.exceptions.AccessDenied"


# ── Control of the server ────────────────────────────────────────────────────

def test_s4_29_no_other_service_can_ask_docker_for_a_container(docker_available):
    """DEF-125: with it, a flaw in any application gives the whole server."""
    if not docker_available:
        pytest.skip("docker CLI not reachable without sudo")

    def docker(*args: str) -> str:
        r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def answers(container: str, address: str) -> bool:
        call = f"import urllib.request as u; u.urlopen('http://{address}:2375/_ping', timeout=3)"
        return subprocess.run(["docker", "exec", container, "python", "-c", call],
                              capture_output=True, timeout=60).returncode == 0

    project = ["ps", "--filter", "label=com.docker.compose.project=openhis", "--format", "{{.Names}}"]
    relay = docker(*project, "--filter", "label=com.docker.compose.service=docker-socket-proxy")
    if not relay:
        pytest.skip("the imaging profile is not deployed")
    addresses = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", relay)
    assert answers("openhis-ai-controller-1", "docker-socket-proxy")
    for address in ["docker-socket-proxy", *addresses.split()]:
        assert not answers("openhis-ris-1", address), address


def test_s4_31_the_logs_do_not_say_who_was_searched(docker_available, admin_token, stack_secret):
    """DEF-131: they are kept, copied, and sent to who helps with a problem."""
    if not docker_available:
        pytest.skip("docker CLI not reachable without sudo")
    needs_route("/openmrs/ws/rest/v1/session")
    name = "Zz" + "".join(random.choices(string.ascii_lowercase, k=10))
    patient = new_openmrs_patient(family=name)
    staff = {"Authorization": f"Bearer {admin_token}"}
    deadline = time.monotonic() + 90
    while not httpx.get(f"{PORTAL}/mpi/api/patients", params={"q": name}, headers=staff, timeout=30).json():
        assert time.monotonic() < deadline, "the patient is not in the MPI"
        time.sleep(3)
    lab = (stack_secret("OPENELIS_USER", "admin"), stack_secret("OPENELIS_PASSWORD", "adminADMIN!"))
    for path, query, who in (
            ("/ris/api/patients", {"q": name}, {"headers": staff}),
            ("/openmrs/ws/rest/v1/patient", {"q": name}, {"headers": patient["headers"]}),
            ("/patient-portal/", {"mrn": patient["mrn"]}, {"headers": {"Referer": f"{PORTAL}/?q={name}"}}),
            ("/OpenELIS-Global/rest/patient-search-results", {"lastName": name}, {"auth": lab})):
        httpx.get(f"{PORTAL}{path}", params=query, timeout=60, **who)

    def docker(*args: str) -> str:
        r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
        return r.stdout + r.stderr

    def told() -> list[str]:
        found = []
        for container in docker("ps", "--filter", "label=com.docker.compose.project=openhis",
                                "--format", "{{.Names}}").split():
            log = docker("logs", "--since", "4m", container)
            if "tomcat" in docker("inspect", "-f", "{{.Config.Env}}", container):
                log += docker("exec", container, "sh", "-c", "cat /usr/local/tomcat/logs/*")
            found += [f"{container}: {line[:300]}" for line in log.splitlines()
                      if name in line or patient["mrn"] in line]
        return found

    time.sleep(12)      # Tomcat writes its requests up to 10 seconds later...
    if told():
        time.sleep(6)   # ...and the file of OpenMRS is emptied every 5 seconds
    assert not (kept := told()), "\n".join(kept)


# ── Headers that nginx adds ──────────────────────────────────────────────────

@pytest.mark.parametrize("page", ["/", "/admin/", "/patient-portal/", "/openmrs/spa/", "/ohif/",
                                  "/keycloak/realms/openhis/account/", "/no-such-page"])
def test_s4_26_no_other_site_can_show_a_page_inside_its_own(page):
    r = httpx.get(f"{PORTAL}{page}", timeout=10)
    if r.status_code == 502:
        pytest.skip("this module is not deployed")
    # Once each: Keycloak and Odoo send their own.
    assert r.headers.get_list("x-frame-options") == ["SAMEORIGIN"]
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]
    assert r.headers.get_list("referrer-policy") in (["same-origin"], ["no-referrer"])
