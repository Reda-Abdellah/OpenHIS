"""DEF-049: the numbers the analytics dashboard shows, read through the hub.

A number that could not be read is null. It must never be 0, which means that
the source answered and has none.
"""
from datetime import datetime, timezone

import httpx
import pytest

OMRS  = "http://openmrs-hub-test:9998/openmrs/ws"
STORE = "http://oe-fhir-store:8080/fhir"
PATH  = "/api/context/counts"

FAILURES = {
    "refused":      {"return_value": httpx.Response(400)},
    "500":          {"return_value": httpx.Response(500)},
    "sso-redirect": {"return_value": httpx.Response(302, headers={"Location": "/login"})},
    "html":         {"return_value": httpx.Response(200, text="<html>login</html>")},
    "no-total":     {"return_value": httpx.Response(200, json={"resourceType": "Bundle"})},
    "timeout":      {"side_effect": httpx.ReadTimeout("slow")},
    "unreachable":  {"side_effect": httpx.ConnectError("down")},
}
EMR = {"patients": 120, "patients_updated_today": 3, "active_visits": 7}
LAB = {"lab_tests_pending": 0, "lab_tests_completed": 41}


@pytest.fixture
def queries(client, keycloak):
    """The one upstream query behind each count. `client` comes first: the hub
    must be started before HTTP is mocked."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    routes = {
        "patients": keycloak.get(
            f"{OMRS}/fhir2/R4/Patient", params__eq={"_summary": "count"}),
        "patients_updated_today": keycloak.get(
            f"{OMRS}/fhir2/R4/Patient",
            params__eq={"_lastUpdated": f"ge{today}", "_summary": "count"}),
        "active_visits": keycloak.get(
            f"{OMRS}/rest/v1/visit",
            params__contains={"includeInactive": "false", "totalCount": "true"}),
        "lab_tests_pending": keycloak.get(
            f"{STORE}/ServiceRequest", params__eq={"status": "active", "_summary": "count"}),
        "lab_tests_completed": keycloak.get(
            f"{STORE}/DiagnosticReport", params__eq={"status": "final", "_summary": "count"}),
    }
    for name, route in routes.items():
        n = {**EMR, **LAB}[name]
        route.mock(return_value=httpx.Response(
            200, json={"totalCount": n, "results": [{"uuid": "visit-1"}]}
            if name == "active_visits" else {"resourceType": "Bundle", "total": n}))
    return routes


@pytest.fixture
def deployed(monkeypatch):
    from app import config
    return lambda *profiles: monkeypatch.setattr(config, "_PROFILES", set(profiles))


def _audit(client):
    return [(e["resource_type"], e["status"], e["detail"])
            for e in client.get("/api/audit?event_type=context_read").json()["events"]]


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


def test_every_count_and_nothing_else(client, queries):
    r = client.get(PATH)
    assert r.status_code == 200
    assert r.json() == {**EMR, **LAB}   # a source that answers 0 stays 0
    assert _audit(client) == [("counts", "ok", "")]


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES)
@pytest.mark.parametrize("name", [*EMR, *LAB])
def test_one_unreadable_source_is_null_and_costs_nothing_else(
        client, queries, caplog, name, failure):
    queries[name].mock(**{"return_value": None, "side_effect": None, **failure})
    assert client.get(PATH).json() == {**EMR, **LAB, name: None}
    assert len([m for m in _warnings(caplog) if name in m]) == 1
    assert _audit(client) == [("counts", "ok", f"unavailable: {name}")]


def test_openmrs_counts_are_null_without_a_token(client, queries, keycloak):
    from app import token
    token._cache["expires_at"] = 0
    keycloak.post(token.KEYCLOAK_TOKEN_URL).mock(return_value=httpx.Response(503))
    assert client.get(PATH).json() == {**dict.fromkeys(EMR), **LAB}


def test_a_read_that_got_nothing_is_audited_as_failed(client, queries, deployed):
    deployed("laboratory")
    for name in LAB:
        queries[name].mock(return_value=httpx.Response(503))
    assert client.get(PATH).json() == dict.fromkeys(LAB)
    assert [status for _, status, _ in _audit(client)] == ["failed"]


def test_a_module_that_is_not_deployed_is_not_a_failure(client, queries, deployed, caplog):
    """No key at all: null would read as an outage."""
    deployed("emr", "analytics")
    assert client.get(PATH).json() == EMR
    assert not any(queries[name].called for name in LAB)
    assert _warnings(caplog) == []
    assert _audit(client) == [("counts", "ok", "")]
