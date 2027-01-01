"""
End-to-end test configuration — live-stack scenarios.

These tests walk the Verification & Validation scenarios against a running
platform (`make up`). They are opt-in:

    pytest tests/e2e --e2e
    OPENHIS_E2E=1 pytest tests/e2e
    make e2e

Shared fixtures:
- `admin_token`     — JWT with admin + all clinical roles, acquired from Keycloak
                      via the e2e-test-sa service-account client (auto-provisioned
                      on first run using the Keycloak master admin credentials).
- `noauth_token`    — JWT from a service account with zero roles (for RBAC tests).
- `patient_token`   — JWT from a service account with only the `patient` role
                      (for gate tests asserting 403 on clinical-only routes).
- `auth_hdrs`       — {"Authorization": f"Bearer {admin_token}"} convenience.
- `http`            — preconfigured httpx.Client keyed on the portal URL.
- `admin_api`       — httpx.Client rooted at /admin/api.
- `mpi_api`         — httpx.Client rooted at /mpi/api.
- `hub_api`         — httpx.Client rooted at /integration-hub/api.
- `hl7_api`         — httpx.Client rooted at /hl7/api.
- `ris_api`         — httpx.Client rooted at /ris/api.
- `orthanc`         — httpx.Client rooted at /orthanc (admin bearer token — the
                      nginx njs guard gates /orthanc/ behind /_auth/radiologist).
- `simulator_api`   — httpx.Client rooted at /simulator/api.
- `ai_api`          — httpx.Client rooted at /ai-controller/api.
- `openmrs_patient` — a patient created in OpenMRS (uuid, mrn, API headers).
- `place_openmrs_order` — function that places an order for this patient.
- `docker_available`— True if `docker ps` succeeds without sudo (gates Scenario 6).
- `openelis_store`  — base URL of the OpenELIS FHIR store (needs docker).

Cleanup: every fixture that creates platform state tags it with the `E2E-` MRN
prefix or `e2e-test` label so `_cleanup_e2e_data()` can remove it at session end.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from typing import Iterator

import httpx
import pytest


# ── Configuration ───────────────────────────────────────────────────────────


def env_secret(name: str, default: str, key: str | None = None) -> str:
    """Environment variable, else the repo's .env (written by `opm init`), else default."""
    if name in os.environ:
        return os.environ[name]
    env_file = Path(__file__).parents[2] / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith(f"{key or name}="):
                return line.partition("=")[2].strip() or default
    return default


PORTAL          = os.getenv("OPENHIS_PORTAL_URL",   "http://localhost")
KEYCLOAK_ADMIN  = os.getenv("KEYCLOAK_MASTER_USER", "admin")
KEYCLOAK_PASS   = env_secret("KEYCLOAK_MASTER_PASS", "admin", key="KEYCLOAK_ADMIN_PASSWORD")
REALM           = os.getenv("KEYCLOAK_REALM",       "openhis")
E2E_MRN_PREFIX  = "E2E-"
E2E_SA_CLIENT   = "e2e-test-sa"
E2E_NOAUTH_SA   = "e2e-noauth-sa"   # zero-roles SA for RBAC tests
E2E_PATIENT_SA  = "e2e-patient-sa"  # patient-role-only SA for gate tests


def needs_route(path: str) -> None:
    """Skip when the running profiles do not serve *path*. nginx then answers
    with the page of the portal, or with 502 if it still has the route."""
    page = httpx.get(f"{PORTAL}{path}", timeout=10)
    if page.status_code in (404, 502) or page.text == httpx.get(f"{PORTAL}/", timeout=10).text:
        pytest.skip(f"{path} is not part of the running profiles")


# ── Pytest plumbing ─────────────────────────────────────────────────────────

def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--e2e", action="store_true", default=False,
        help="Run end-to-end V&V scenarios against a live stack",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "e2e: marks tests as end-to-end scenarios (require live stack)"
    )
    config.addinivalue_line(
        "markers", "resilience: requires docker socket access (Scenario 6)"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list) -> None:
    if config.getoption("--e2e") or os.getenv("OPENHIS_E2E"):
        return
    skip = pytest.mark.skip(reason="e2e tests require --e2e or OPENHIS_E2E=1")
    for item in items:
        if "e2e" in item.keywords:
            item.add_marker(skip)


# ── Live-stack precondition ─────────────────────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def _live_stack() -> None:
    """Skip the entire e2e suite if the portal is not reachable."""
    try:
        r = httpx.get(f"{PORTAL}/health", timeout=3)
        assert r.status_code == 200
    except Exception as e:
        pytest.skip(f"Live stack not reachable at {PORTAL}: {e}", allow_module_level=True)


# ── Keycloak provisioning ───────────────────────────────────────────────────

def _master_admin_token() -> str:
    r = httpx.post(
        f"{PORTAL}/keycloak/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id":  "admin-cli",
            "username":   KEYCLOAK_ADMIN,
            "password":   KEYCLOAK_PASS,
        },
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def _ensure_sa_client(admin_tok: str, client_id: str, roles: list[str]) -> str:
    """
    Idempotently create a confidential service-account client with the given
    realm roles, the audience mapper for `openhis-platform`, and the realm-
    roles mapper. Returns the client's secret.
    """
    base = f"{PORTAL}/keycloak/admin/realms/{REALM}"
    hdrs = {"Authorization": f"Bearer {admin_tok}"}

    r = httpx.get(f"{base}/clients", params={"clientId": client_id}, headers=hdrs, timeout=10)
    r.raise_for_status()
    found = r.json()

    if not found:
        create = httpx.post(
            f"{base}/clients",
            headers={**hdrs, "Content-Type": "application/json"},
            json={
                "clientId":                   client_id,
                "enabled":                    True,
                "publicClient":               False,
                "serviceAccountsEnabled":     True,
                "directAccessGrantsEnabled":  False,
                "standardFlowEnabled":        False,
                "implicitFlowEnabled":        False,
                "protocol":                   "openid-connect",
                "protocolMappers": [
                    {
                        "name":           "realm-roles",
                        "protocol":       "openid-connect",
                        "protocolMapper": "oidc-usermodel-realm-role-mapper",
                        "config": {
                            "claim.name":          "roles",
                            "jsonType.label":      "String",
                            "multivalued":         "true",
                            "id.token.claim":      "true",
                            "access.token.claim":  "true",
                            "userinfo.token.claim":"true",
                        },
                    },
                    {
                        "name":           "openhis-platform-audience",
                        "protocol":       "openid-connect",
                        "protocolMapper": "oidc-audience-mapper",
                        "config": {
                            "included.custom.audience": "openhis-platform",
                            "id.token.claim":           "false",
                            "access.token.claim":       "true",
                        },
                    },
                ],
            },
            timeout=10,
        )
        create.raise_for_status()
        r = httpx.get(f"{base}/clients", params={"clientId": client_id}, headers=hdrs, timeout=10)
        r.raise_for_status()
        found = r.json()

    client_uuid = found[0]["id"]
    # One token serves the whole session, longer than the 5 minutes of the realm.
    httpx.put(f"{base}/clients/{client_uuid}", headers=hdrs, timeout=10, json={
        **found[0], "attributes": {**found[0].get("attributes", {}), "access.token.lifespan": "3600"},
    }).raise_for_status()

    # Assign realm roles to the client's service-account user (idempotent).
    sa_user_id = httpx.get(
        f"{base}/clients/{client_uuid}/service-account-user",
        headers=hdrs, timeout=10,
    ).json()["id"]

    existing_roles = {
        r_["name"]
        for r_ in httpx.get(
            f"{base}/users/{sa_user_id}/role-mappings/realm",
            headers=hdrs, timeout=10,
        ).json()
    }
    want = set(roles) - existing_roles
    if want:
        all_roles = httpx.get(f"{base}/roles", headers=hdrs, timeout=10).json()
        assign = [{"id": r_["id"], "name": r_["name"]} for r_ in all_roles if r_["name"] in want]
        if assign:
            r2 = httpx.post(
                f"{base}/users/{sa_user_id}/role-mappings/realm",
                headers={**hdrs, "Content-Type": "application/json"},
                json=assign,
                timeout=10,
            )
            r2.raise_for_status()

    secret = httpx.get(
        f"{base}/clients/{client_uuid}/client-secret",
        headers=hdrs, timeout=10,
    ).json()["value"]
    return secret


def _sa_token(client_id: str, secret: str) -> str:
    r = httpx.post(
        f"{PORTAL}/keycloak/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type":    "client_credentials",
            "client_id":     client_id,
            "client_secret": secret,
        },
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["access_token"]


# ── Token fixtures ──────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def admin_token() -> str:
    """
    Service-account JWT with every clinical role + admin. Created on first run
    and reused across sessions. Requires the Keycloak master admin password
    (from .env, else `admin`; override via KEYCLOAK_MASTER_PASS env var).
    """
    try:
        master = _master_admin_token()
    except Exception as e:
        pytest.skip(f"Cannot reach Keycloak master realm: {e}")

    secret = _ensure_sa_client(
        master,
        E2E_SA_CLIENT,
        roles=["admin", "clinician", "radiologist", "lab-tech",
               "pharmacist", "patient", "internal-sync"],
    )
    return _sa_token(E2E_SA_CLIENT, secret)


@pytest.fixture(scope="session")
def noauth_token() -> str:
    """
    Service-account JWT with zero additional realm roles. Used by RBAC tests
    to assert that protected endpoints return 403 for a valid-but-unauthorised
    caller (distinct from a missing-token 401).
    """
    try:
        master = _master_admin_token()
    except Exception as e:
        pytest.skip(f"Cannot reach Keycloak master realm: {e}")
    secret = _ensure_sa_client(master, E2E_NOAUTH_SA, roles=[])
    return _sa_token(E2E_NOAUTH_SA, secret)


@pytest.fixture(scope="session")
def patient_token() -> str:
    """
    Service-account JWT carrying only the `patient` realm role. Used by gate
    tests to assert that clinical-only routes (e.g. the nginx njs guard on
    /orthanc/) return 403 for an authenticated-but-unauthorised caller.
    """
    try:
        master = _master_admin_token()
    except Exception as e:
        pytest.skip(f"Cannot reach Keycloak master realm: {e}")
    secret = _ensure_sa_client(master, E2E_PATIENT_SA, roles=["patient"])
    return _sa_token(E2E_PATIENT_SA, secret)


@pytest.fixture
def auth_hdrs(admin_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_token}"}


# ── HTTP clients ────────────────────────────────────────────────────────────

def _client(base_path: str, token: str | None = None) -> httpx.Client:
    hdrs = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.Client(base_url=f"{PORTAL}{base_path}", headers=hdrs, timeout=15)


@pytest.fixture
def http(admin_token: str) -> Iterator[httpx.Client]:
    with _client("", admin_token) as c:
        yield c


@pytest.fixture
def admin_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/admin/api", admin_token) as c:
        yield c


@pytest.fixture
def mpi_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/mpi/api", admin_token) as c:
        yield c


@pytest.fixture
def hub_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/integration-hub/api", admin_token) as c:
        yield c


@pytest.fixture
def hl7_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/hl7/api", admin_token) as c:
        yield c


@pytest.fixture
def ris_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/ris/api", admin_token) as c:
        yield c


@pytest.fixture
def analytics_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/analytics/api", admin_token) as c:
        yield c


@pytest.fixture
def simulator_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/simulator/api", admin_token) as c:
        yield c


@pytest.fixture
def ai_api(admin_token: str) -> Iterator[httpx.Client]:
    with _client("/ai-controller/api", admin_token) as c:
        yield c


@pytest.fixture
def orthanc(admin_token: str) -> Iterator[httpx.Client]:
    """
    Orthanc REST API client. The nginx njs guard fronts /orthanc/ with
    auth_request /_auth/radiologist (the ONLY auth layer before the DICOM
    store), so every request must carry a radiologist/clinician/admin bearer
    token — the admin SA token satisfies the gate.
    """
    with _client("/orthanc", admin_token) as c:
        yield c


@pytest.fixture
def portal_api() -> Iterator[httpx.Client]:
    """
    Patient-portal HTTP client. Intentionally no Authorization header — the
    portal owns its own session model (POST /api/auth/login → opaque session
    UUID, validated in-process) and the global JWTMiddleware skips /api/me,
    /api/health and /api/auth/* on this service.
    """
    with _client("/patient-portal/api") as c:
        yield c


# ── Test-data helpers ───────────────────────────────────────────────────────

@pytest.fixture
def fresh_mrn() -> str:
    """Return a unique MRN tagged `E2E-<hex>` — caught by the session cleanup."""
    return f"{E2E_MRN_PREFIX}{uuid.uuid4().hex[:10].upper()}"


@pytest.fixture(scope="session", autouse=True)
def _cleanup_e2e_data(request) -> Iterator[None]:
    """
    Session teardown notice.

    MPI has no DELETE route on /api/patients (see `services/mpi/routers/patients.py`),
    so true cleanup isn't possible from the API. Every `fresh_mrn` is UUID-scoped
    and unique, so repeat runs never collide. This fixture only reports leftover
    `E2E-*` rows so the developer can decide whether to truncate the DB manually.
    """
    yield
    try:
        master = _master_admin_token()
        secret = _ensure_sa_client(
            master, E2E_SA_CLIENT,
            roles=["admin", "clinician", "radiologist", "lab-tech",
                   "pharmacist", "patient", "internal-sync"],
        )
        tok = _sa_token(E2E_SA_CLIENT, secret)
        r = httpx.get(
            f"{PORTAL}/mpi/api/patients",
            headers={"Authorization": f"Bearer {tok}"}, timeout=10,
        )
        if r.status_code == 200:
            leftover = [p["mrn"] for p in r.json() if p.get("mrn", "").startswith(E2E_MRN_PREFIX)]
            if leftover:
                terminal = request.config.pluginmanager.get_plugin("terminalreporter")
                if terminal:
                    terminal.write_line(
                        f"\n[e2e cleanup] {len(leftover)} leftover master_patients "
                        f"tagged {E2E_MRN_PREFIX}* remain in MPI (no DELETE route available).",
                    )
    except Exception:
        pass


# ── Event-stream helpers ────────────────────────────────────────────────────

def wait_for_event(
    admin_client: httpx.Client,
    event_type: str,
    *,
    timeout: float = 10.0,
    since_id: str | None = None,
) -> dict | None:
    """
    Poll `/admin/api/events/recent` until an event matching `event_type` appears
    (optionally strictly newer than `since_id`), or the timeout elapses.
    Returns the event dict, or None if no match in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = admin_client.get("/events/recent", params={"limit": 200})
        if r.status_code == 200:
            for ev in r.json():
                if ev.get("type") != event_type:
                    continue
                if since_id is not None and ev.get("id", "") <= since_id:
                    continue
                return ev
        time.sleep(0.5)
    return None


def latest_event_id(admin_client: httpx.Client) -> str:
    """Return the Redis Stream ID of the newest event, or '0-0' if stream empty."""
    r = admin_client.get("/events/recent", params={"limit": 1})
    if r.status_code == 200 and r.json():
        return r.json()[-1].get("id", "0-0")
    return "0-0"


# ── Docker availability (Scenario 6) ────────────────────────────────────────

@pytest.fixture(scope="session")
def stack_secret():
    """stack_secret(name, dev_default): a value the running stack was given."""
    return env_secret


@pytest.fixture
def openelis_orders(stack_secret):
    """Function that searches an order (its OpenMRS uuid) in the list of
    electronic orders of OpenELIS. The whole list comes by pages of 100.
    """
    auth = stack_secret("OPENELIS_USER", "admin"), stack_secret("OPENELIS_PASSWORD", "adminADMIN!")

    def search(order: str) -> list[dict]:
        r = httpx.get(f"{PORTAL}/OpenELIS-Global/rest/ElectronicOrders", timeout=30, auth=auth,
                      params={"searchType": "IDENTIFIER", "searchValue": order, "useAllInfo": "true"})
        assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
        return r.json()["eOrders"] or []

    return search


@pytest.fixture
def openelis_pages(stack_secret, monkeypatch):
    """(get, post): the requests of the pages of OpenELIS."""
    # They keep their data in the session, and its cookie is "Secure".
    monkeypatch.setattr(DefaultCookiePolicy, "return_ok_secure", lambda *_: True)
    lab = httpx.Client(base_url=f"{PORTAL}/OpenELIS-Global/", timeout=60,
                       headers={"X-CSRF-Token": "unused"},
                       auth=(stack_secret("OPENELIS_USER", "admin"),
                             stack_secret("OPENELIS_PASSWORD", "adminADMIN!")))

    def get(path: str, **params) -> httpx.Response:
        r = lab.get(path, params=params)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        return r

    def post(path: str, body: dict) -> None:
        r = lab.post(path, json=body)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"

    with lab:
        yield get, post


@pytest.fixture
def openmrs_patient() -> dict:
    return new_openmrs_patient()


def new_openmrs_number() -> str:
    """OpenMRS's required identifier type uses a LuhnMod30 check digit."""
    alpha = "0123456789ACDEFGHJKLMNPRTUVWXY"
    base = f"E2E{uuid.uuid4().int % 10_000_000}"
    total = 0
    for i, ch in enumerate(reversed(base)):
        v = alpha.index(ch)
        v = v * 2 if i % 2 == 0 else v
        total += v // 30 + v % 30
    return base + alpha[(30 - total % 30) % 30]


def new_openmrs_patient(mrn: str | None = None, given: str = "Endtoend",
                        family: str = "Probe") -> dict:         # OpenELIS: no digit
    """A new OpenMRS patient: `uuid`, `mrn` (its OpenMRS ID) and the `headers`
    to call the OpenMRS API with the hub's own machine identity (bearer path
    provisioned by openmrs-init). Skips when its secret is neither in .env nor
    the dev default.
    """
    tok_r = httpx.post(
        f"{PORTAL}/keycloak/realms/{REALM}/protocol/openid-connect/token",
        data={"grant_type": "client_credentials",
              "client_id": "integration-hub-sa",
              "client_secret": env_secret("INTEGRATION_HUB_KC_CLIENT_SECRET",
                                          "integration-hub-sa-secret")},
        timeout=10,
    )
    if tok_r.status_code != 200:
        pytest.skip("cannot mint integration-hub-sa token (non-dev secret?)")
    headers = {
        "Authorization": f"Bearer {tok_r.json()['access_token']}",
        "Content-Type": "application/fhir+json",
    }

    mrn = mrn or new_openmrs_number()
    p_r = httpx.post(
        f"{PORTAL}/openmrs/ws/fhir2/R4/Patient",
        json={
            "resourceType": "Patient",
            "name": [{"family": family, "given": [given]}],
            "gender": "female", "birthDate": "1985-03-05",      # DEF-114: not 05-05
            "identifier": [{"use": "official", "type": {"text": "OpenMRS ID"}, "value": mrn}],
        },
        headers=headers, timeout=60,
    )
    assert p_r.status_code == 201, (
        f"OpenMRS patient seed failed: {p_r.status_code} {p_r.text[:200]}"
    )
    return {"uuid": p_r.json()["id"], "mrn": mrn, "headers": headers}


@pytest.fixture
def place_openmrs_order(openmrs_patient):
    return openmrs_orders(openmrs_patient)


def openmrs_orders(patient: dict):
    """Function that orders a concept (its uuid) for `patient`, as a
    clinician does, and returns the uuid of the order. The FHIR API of OpenMRS
    cannot create orders, its REST API can.
    """
    provider = "f9badd80-ab76-11e2-9e96-0800200c9a66"       # "Unknown Provider"

    def create(resource: str, body: dict) -> str:
        r = httpx.post(f"{PORTAL}/openmrs/ws/rest/v1/{resource}", json=body, timeout=60,
                       headers={"Authorization": patient["headers"]["Authorization"]})
        assert r.status_code == 201, f"OpenMRS {resource}: {r.status_code} {r.text[:300]}"
        return r.json()["uuid"]

    encounter = create("encounter", {
        "patient": patient["uuid"],
        "encounterType": "39da3525-afe4-45ff-8977-c53b7b359158",        # Order
        "encounterProviders": [{
            "provider": provider,
            "encounterRole": "240b26f9-dd88-4172-823d-4a8bfeb7841f"}],  # Clinician
    })

    def place(concept: str, **fields) -> str:
        return create("order", {
            "type": "testorder", "action": "NEW", "patient": patient["uuid"],
            "concept": concept, "encounter": encounter, "orderer": provider,
            "careSetting": "6f0c9a92-6f24-11e3-af88-005056821db0",      # Outpatient
            **fields})
    return place


@pytest.fixture(scope="session")
def docker_available() -> bool:
    """True iff `docker ps` works without sudo. Gates resilience scenarios."""
    if shutil.which("docker") is None:
        return False
    try:
        r = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


@pytest.fixture
def openelis_store(docker_available) -> str:
    """Base URL of OpenELIS's FHIR store, on its container's own address (Linux).

    nginx refuses this store to anyone outside the containers (DEF-057). Asked for
    each test: a restart (S6) can change the address.
    """
    if not docker_available:
        pytest.skip("docker is needed to reach the OpenELIS FHIR store")
    name = subprocess.run(
        ["docker", "ps", "--filter", "name=oe-fhir-store", "--format", "{{.Names}}"],
        capture_output=True, text=True, timeout=5,
    ).stdout.split()
    if not name:
        pytest.skip("oe-fhir-store is not running (laboratory profile)")
    address = subprocess.run(
        ["docker", "inspect", "-f",
         "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name[0]],
        capture_output=True, text=True, timeout=5, check=True,
    ).stdout.strip()
    return f"http://{address}:8080/fhir"
