"""Adapter contract §6 (T-14 / DEF-016): an adapter raises when the call failed.

"No results" and "could not ask" must stay distinguishable: the worker only
retries what raised.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

OMRS = "http://openmrs-hub-test:9998/openmrs/ws/fhir2/R4"
OE   = "http://openelis-hub-test:9998/OpenELIS-Global/fhir"

PATIENT = {"resourceType": "Patient", "id": "p-1", "identifier": [{"value": "MRN-1"}]}
ORDER   = {"resourceType": "ServiceRequest", "id": "sr-1", "identifier": [{"value": "SR-1"}],
           "meta": {"lastUpdated": "2026-12-27T10:00:00.000+00:00"}}


@pytest.fixture
def adapters(client):
    from app.services import odoo, openelis, openmrs
    return {"openmrs": openmrs, "openelis": openelis, "odoo": odoo}


@pytest.fixture
def upstream(keycloak):
    return keycloak


CALLS = [
    ("openmrs", "get_recent_patients", ()),
    ("openmrs", "get_service_requests", (0,)),
    ("openmrs", "get_resource", ("Patient", "p-1")),
    ("openmrs", "get_order", ("sr-1",)),
    ("openmrs", "post_diagnostic_report", ({"resourceType": "DiagnosticReport"},)),
    ("openmrs", "find_patient_uuid", ("MRN-1",)),
    ("openmrs", "find_concepts", ("LOINC", "718-7")),
    ("openmrs", "delete_resource", ("Observation", "o-1")),
    ("openelis", "upsert_patient", (PATIENT,)),
    ("openelis", "put_service_request", (ORDER, "oe-1")),
    ("openelis", "get_linked_patient_id", ("p-1",)),
    ("openelis", "get_completed_reports", ()),
    ("openelis", "get_rejected_orders", ()),
    ("openelis", "get_diagnostic_report", ("dr-1",)),
    ("openmrs", "close_sessions", ("alice",)),
    ("openelis", "close_sessions", ("alice",)),
    ("openmrs", "count_resources", ("Patient",)),
    ("openmrs", "count_active_visits", ()),
    ("openelis", "count_tests", ("ServiceRequest", "active")),
]


@pytest.mark.parametrize("app,name,args", CALLS, ids=[c[1] for c in CALLS])
def test_http_500_raises(adapters, upstream, app, name, args):
    upstream.route().mock(return_value=httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(getattr(adapters[app], name)(*args))


@pytest.mark.parametrize("app,name,args", CALLS, ids=[c[1] for c in CALLS])
def test_unreachable_raises(adapters, upstream, app, name, args):
    upstream.route().mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(getattr(adapters[app], name)(*args))


@pytest.mark.parametrize("app,name,args", [
    ("openmrs", "get_recent_patients", ()),
    ("openmrs", "get_service_requests", (0,)),
    ("openelis", "get_completed_reports", ()),
    ("openelis", "get_rejected_orders", ()),
])
def test_empty_bundle_is_not_an_error(adapters, upstream, app, name, args):
    upstream.route().mock(return_value=httpx.Response(200, json={"resourceType": "Bundle"}))
    assert asyncio.run(getattr(adapters[app], name)(*args)) == []


def test_an_order_sent_twice_is_one_order(adapters, upstream):
    """The answer to the first call can be lost. OpenELIS would reject the second
    one as a duplicate, even if it has accepted the first."""
    store = "http://oe-fhir-store:8080/fhir"
    upstream.get(f"{store}/Task/sr-1").mock(side_effect=[
        httpx.Response(404), httpx.Response(200, json={"id": "sr-1", "status": "accepted"})])
    post = upstream.post(store).mock(return_value=httpx.Response(200, json={}))
    for _ in range(2):
        assert asyncio.run(adapters["openelis"].put_service_request(ORDER, "oe-1")) == "sr-1"
    assert post.call_count == 1


def test_patient_without_identifier_raises(adapters):
    with pytest.raises(ValueError):
        asyncio.run(adapters["openelis"].upsert_patient({"id": "p-1"}))


def test_completed_reports_are_read_newest_first(adapters, upstream):
    """Without a sort the page never moves: result 51 would not be seen."""
    route = upstream.get(path__regex=r".*/DiagnosticReport$").mock(
        return_value=httpx.Response(200, json={}))
    asyncio.run(adapters["openelis"].get_completed_reports())
    assert route.calls[0].request.url.params["_sort"] == "-_lastUpdated"


def test_odoo_unreachable_raises(adapters, monkeypatch):
    def refuse(*_):
        raise ConnectionRefusedError("refused")
    monkeypatch.setattr(adapters["odoo"].xmlrpc.client, "ServerProxy", refuse)
    with pytest.raises(ConnectionRefusedError):
        asyncio.run(adapters["odoo"].upsert_patient(PATIENT))


def test_odoo_refused_login_raises(adapters, monkeypatch):
    class Common:
        def authenticate(self, *_):
            return False
    monkeypatch.setattr(adapters["odoo"], "_common", Common)
    with pytest.raises(RuntimeError):
        asyncio.run(adapters["odoo"].upsert_patient(PATIENT))


def test_context_read_still_answers_404_when_openelis_is_down(client, upstream):
    """Documented failure model of /api/context: 404, never 5xx."""
    upstream.route().mock(return_value=httpx.Response(503))
    assert client.get("/api/context/diagnostic-report/dr-1").status_code == 404
