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
    ("openmrs", "post_resource", ({"resourceType": "DiagnosticReport"},)),
    ("openmrs", "find_patient_uuid", ("MRN-1",)),
    ("openmrs", "find_concepts", ("LOINC", "718-7")),
    ("openmrs", "delete_resource", ("Observation", "o-1")),
    ("openelis", "upsert_patient", (PATIENT,)),
    ("openelis", "put_service_request", (ORDER, PATIENT)),
    ("openelis", "get_linked_patient", ("p-1",)),
    ("openelis", "get_results", (0,)),
    ("openelis", "get_observations", ({"result": [{"reference": "Observation/o-1"}]},)),
    ("openelis", "get_unit", ("718-7", "HGB")),
    ("openelis", "get_rejected_orders", ()),
    ("openelis", "get_report", ("dr-1",)),
    ("openelis", "get_specimen", ({"specimen": [{"reference": "Specimen/s-1"}]},)),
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
    ("openelis", "get_results", (0,)),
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
        assert asyncio.run(adapters["openelis"].put_service_request(ORDER, PATIENT)) == "sr-1"
    assert post.call_count == 1


def test_patient_without_identifier_raises(adapters):
    with pytest.raises(ValueError):
        asyncio.run(adapters["openelis"].upsert_patient({"id": "p-1"}))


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


def test_an_outage_does_not_say_that_a_report_is_gone(client, upstream):
    """The HL7 gateway tries again after a 503, not after a 404."""
    upstream.route().mock(return_value=httpx.Response(503))
    assert client.get("/api/context/lab-results/dr-1").status_code == 503
