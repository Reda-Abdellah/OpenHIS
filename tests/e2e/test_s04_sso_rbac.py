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
"""
import html
import re
import socket
import ssl
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path

import pytest
import httpx

from .conftest import env_secret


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

    def test_s4_7_orthanc_no_token_is_401(self):
        r = httpx.get(f"{PORTAL}/orthanc/system", timeout=5)
        assert r.status_code == 401, (
            f"tokenless /orthanc/system returned {r.status_code} — "
            "the njs radiologist gate is not enforcing auth"
        )

    def test_s4_8_orthanc_admin_token_is_200(self, admin_token):
        r = httpx.get(
            f"{PORTAL}/orthanc/system",
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=10,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert "Version" in body, f"unexpected /orthanc/system body: {body}"

    def test_s4_9_orthanc_patient_role_token_is_403(self, patient_token):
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


def _needs(profile_url: str) -> None:
    if httpx.get(f"{PORTAL}{profile_url}", timeout=10).status_code in (404, 502):
        pytest.skip(f"{profile_url} is not part of the running profiles")


def _sign_in(browser: httpx.Client, start: str) -> httpx.Response:
    """Follow *start* to the login page, sign in as admin, return where it ends."""
    page = browser.get(f"{PUBLIC_URL}{start}")
    assert str(page.url).startswith(f"{PUBLIC_URL}/keycloak/"), page.url
    assert page.status_code == 200, "Keycloak refuses the return address"
    form = re.search(r'id="kc-form-login"[^>]*action="([^"]+)"', page.text)
    assert form, "no login form"
    done = browser.post(html.unescape(form[1]), data={
        "username": "admin", "password": env_secret("ADMIN_PASS", "admin123")})
    if "kc-form-login" in done.text:
        pytest.skip("ADMIN_PASS is no longer the password of the admin user")
    return done


class TestS4_PublicAddress:

    @pytest.mark.parametrize("client_id", ["openhis-spa", "openhis-admin-spa"])
    @pytest.mark.parametrize("back,expected", [
        (f"{PUBLIC_URL}/admin/", 200),
        ("https://elsewhere.example.org/admin/", 400),
        (f"{PUBLIC_URL}.example.org/admin/", 400),
    ])
    def test_s4_11_sign_in_returns_to_the_public_address_only(
            self, browser, client_id, back, expected):
        r = browser.get(f"{PUBLIC_URL}/keycloak/realms/openhis/protocol/openid-connect/auth", params={
            "client_id": client_id, "response_type": "code", "scope": "openid",
            "redirect_uri": back, "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256"})
        assert r.status_code == expected, f"{client_id} -> {back}: {r.status_code}"

    def test_s4_12_openmrs_sign_in(self, browser):
        _needs("/openmrs/health/started")
        _sign_in(browser, "/openmrs/oauth2login")
        session = browser.get(f"{PUBLIC_URL}/openmrs/ws/rest/v1/session").json()
        assert session["authenticated"] is True

    def test_s4_13_openelis_sign_in(self, browser):
        _needs("/OpenELIS-Global/LoginPage")
        done = _sign_in(browser, f"/OpenELIS-Global/oauth2/authorization/{HOST}")
        assert str(done.url).startswith(f"{PUBLIC_URL}/OpenELIS-Global/"), done.url
        session = browser.get(f"{PUBLIC_URL}/OpenELIS-Global/session").json()
        assert session["authenticated"] is True

    @pytest.mark.skipif(PUBLIC_URL == "http://localhost", reason="this site has no https:// address")
    def test_s4_14_plain_http_goes_to_https(self, browser):
        r = browser.get(f"http://{HOST}/admin/?a=1", follow_redirects=False)
        assert r.status_code == 301
        assert r.headers["location"] == f"{PUBLIC_URL}/admin/?a=1"
