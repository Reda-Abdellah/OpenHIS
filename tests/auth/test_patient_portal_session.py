"""
Patient-portal session versus platform JWT, with real JWT validation active
(DEF-013).

The portal's users are not Keycloak principals: login returns an opaque
session id that only the portal's own ``require_auth`` understands. The unit
suite runs with DEV_MODE=true, where the JWT middleware is a no-op, so only
this suite sees the two layers together, as in the analytics profile.
"""
import httpx
import pytest
import respx
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

import harness

OPENMRS = "http://openmrs-portal-test:9997"
HUB = "http://hub-portal-test:9997"
PATIENT = {
    "resourceType": "Patient", "id": "P-001", "birthDate": "1985-03-15",
    "name": [{"given": ["Jane"], "family": "Doe"}],
    "identifier": [{"value": "MRN-001"}],
}
EMPTY = {"resourceType": "Bundle", "total": 0, "entry": []}

# Every route a caller without credentials may reach. A new entry here is a
# decision to publish the route, never a way to get the suite green.
PUBLIC = {
    ("GET", "/"), ("GET", "/api/health"), ("GET", "/metrics"),
    ("GET", "/docs"), ("GET", "/docs/oauth2-redirect"), ("GET", "/redoc"),
    ("GET", "/openapi.json"),
    ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"),
    # /api/auth/validate is exempt from the middleware but answers 401 itself.
}


@pytest.fixture
def app(tmp_path):
    env = {
        "DB_PATH": f"{tmp_path}/portal.db",
        "ROOT_PATH": "/patient-portal",
        "OPENMRS_URL": OPENMRS,
        "INTEGRATION_HUB_URL": HUB,
    }
    with harness.isolated_service("patient-portal", env=env, init_db=True) as app:
        yield app


@pytest.fixture
def client(app):
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def upstreams():
    """Keycloak token endpoint + clinical upstreams, at the HTTP boundary."""
    with respx.mock(assert_all_called=False) as mock:
        mock.post(host="keycloak-test").respond(
            json={"access_token": "svc", "expires_in": 300})
        record = f"{HUB}/api/context/patients/P-001"
        mock.get(f"{record}/lab-reports").respond(json={"reports": [], "pending": 0})
        mock.get(f"{record}/imaging").respond(json=[])
        fhir = f"{OPENMRS}/openmrs/ws/fhir2/R4"
        mock.get(f"{fhir}/Patient").respond(
            json={"resourceType": "Bundle", "entry": [{"resource": PATIENT}]})
        mock.get(f"{fhir}/Patient/P-001").respond(json=PATIENT)
        mock.route(host="openmrs-portal-test").respond(json=EMPTY)
        yield mock


def _routes(app):
    """(method, path) of every HTTP route; the catch-all stands for itself."""
    for route in iter_route_contexts(app.routes):
        if route.path == "/static":
            yield "GET", "/static/index.html"
            continue
        for method in sorted(route.methods - {"HEAD"}):
            yield method, route.path.replace("{path:path}", "any/deep/link")


def _me_routes(app):
    found = [(m, p) for m, p in _routes(app)
             if p == "/api/me" or p.startswith("/api/me/")]
    assert len(found) >= 10, "route enumeration is broken"
    return found


def _call(client, method, path, headers=None):
    body = {"department": "Cardiology"} if path.endswith("/request") else {}
    return client.request(method, path, headers=headers,
                          json=body if method == "POST" else None)


def test_session_works_from_login_to_logout(app, client, upstreams):
    login = client.post("/api/auth/login",
                        json={"mrn": "MRN-001", "birthdate": "1985-03-15"})
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    session = {"Authorization": f"Bearer {token}"}

    for method, path in _me_routes(app):
        r = _call(client, method, path, session)
        assert r.status_code in (200, 201), f"{method} {path}: {r.status_code} {r.text}"
    assert client.get("/api/me", headers=session).json()["mrn"] == "MRN-001"
    assert client.get("/api/auth/validate", headers=session).status_code == 200

    out = client.post("/api/auth/logout", headers=session, json={"token": token})
    assert out.status_code == 200
    for method, path in _me_routes(app):
        assert _call(client, method, path, session).status_code == 401, (method, path)


def test_me_routes_accept_nothing_but_a_portal_session(app, client, upstreams):
    """A valid platform JWT is not a patient session: no staff token opens /api/me."""
    for method, path in _me_routes(app):
        for headers in (None,
                        {"Authorization": "Bearer not-a-session"},
                        harness.auth_header(["admin", "patient"])):
            r = _call(client, method, path, headers)
            assert r.status_code == 401, f"{method} {path} with {headers}"
            assert r.headers["www-authenticate"] == "Bearer"


def test_no_route_is_public_by_accident(app, client, upstreams):
    reachable = {(m, p) for m, p in _routes(app)
                 if _call(client, m, p).status_code != 401}
    assert reachable == PUBLIC
