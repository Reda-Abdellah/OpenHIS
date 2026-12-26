"""DEF-043: the OpenELIS record of an OpenMRS patient can be found again.

OpenELIS gives a patient its own id, drops every identifier whose system is not
one of its own, and creates nothing at all (while answering 201) when an
identifier has no system, which is how OpenMRS sends them.
"""
import asyncio
import json

import httpx
import pytest

OE    = "http://openelis-hub-test:9998/OpenELIS-Global/fhir"
STORE = "http://oe-fhir-store:8080/fhir"
LINK  = "http://openelis-global.org/pat_stNumber"

POLLED = {"resourceType": "Patient", "id": "omrs-1",
          "identifier": [{"type": {"text": "OpenMRS ID"}, "value": "100GEJ"}],
          "name": [{"family": "Doe", "given": ["Jane"]}]}


class OpenELIS:
    """Its FHIR servlet, and the store it copies its records to."""

    def __init__(self, router):
        self.patients: list[dict] = []
        self.written: list[dict] = []
        self.methods: list[str] = []
        router.route(host="openelis-hub-test").mock(side_effect=self._servlet)
        self.search = router.get(f"{STORE}/Patient").mock(side_effect=self._search)
        self.refuses = False

    def _servlet(self, req):
        if req.method == "GET":
            return httpx.Response(200, json={"resourceType": "Bundle"})
        self.methods.append(req.method)
        self.written.append(json.loads(req.content))
        if self.refuses:
            return httpx.Response(201)
        return httpx.Response(201, json={"resourceType": "Patient", "id": "oe-new"})

    def _search(self, req):
        system, _, value = req.url.params["identifier"].partition("|")
        found = [p for p in self.patients
                 if {"system": system, "value": value} in p["identifier"]]
        return httpx.Response(200, json={"entry": [{"resource": p} for p in found]})


@pytest.fixture
def oe(client, keycloak):
    return OpenELIS(keycloak)


def upsert(patient):
    from app.services import openelis
    return asyncio.run(openelis.upsert_patient(patient))


def linked(oe_id, openmrs_id="omrs-1", **fields):
    return {"resourceType": "Patient", "id": oe_id,
            "identifier": [{"system": LINK, "value": openmrs_id}], **fields}


def test_openmrs_patient_is_created_with_the_link(oe):
    assert upsert(POLLED) == "oe-new"
    [body] = oe.written
    # The identifier without a system is what makes OpenELIS drop the record.
    assert body["identifier"] == [{"system": LINK, "value": "omrs-1"}]
    assert body["name"] == POLLED["name"]


def test_mpi_patient_is_linked_by_its_openmrs_cross_reference(oe):
    mrn = {"system": "urn:openhis:mrn", "value": "100GEJ"}
    upsert({"resourceType": "Patient", "identifier": [
        mrn, {"system": "urn:openhis:openmrs", "value": "omrs-1"}]})
    assert {"system": LINK, "value": "omrs-1"} in oe.written[0]["identifier"]
    assert mrn in oe.written[0]["identifier"]


def test_patient_unknown_to_openmrs_gets_no_link(oe):
    patient = {"resourceType": "Patient",
               "identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}]}
    upsert(patient)
    assert oe.written == [patient]
    assert not oe.search.called


def test_linked_patient_is_left_as_the_laboratory_keeps_it(oe):
    """OpenELIS erases on PUT what the body lacks, such as a national id."""
    oe.patients = [linked("oe-other", "omrs-2"), linked("oe-1")]
    assert upsert(POLLED) == "oe-1"
    assert oe.methods == []


def test_nothing_is_created_when_the_link_could_not_be_looked_up(oe):
    oe.search.mock(return_value=httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        upsert(POLLED)
    assert oe.methods == []


@pytest.mark.parametrize("patient", [
    POLLED, {"identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}]}],
    ids=["from-openmrs", "from-the-mpi"])
def test_patient_refused_by_openelis_is_a_failure(oe, patient):
    """It answers 201 whatever happens, and gives an id only if it created the
    patient. It refuses, among others, names with a digit or in Arabic script."""
    oe.refuses = True
    with pytest.raises(RuntimeError):
        upsert(patient)


def test_two_records_for_one_patient_are_reported(oe):
    oe.patients = [linked("oe-1"), linked("oe-2")]
    with pytest.raises(LookupError):
        upsert(POLLED)
    assert oe.methods == []
