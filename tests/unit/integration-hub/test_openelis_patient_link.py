"""DEF-043: the OpenELIS record of an OpenMRS patient can be found again.

OpenELIS gives a patient its own id, drops every identifier whose system is not
one of its own, and creates nothing at all (while answering 201) when an
identifier has no system, which is how OpenMRS sends them.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

OE    = "http://openelis-hub-test:9998/OpenELIS-Global/fhir"
STORE = "http://oe-fhir-store:8080/fhir"
LINK  = "http://openelis-global.org/pat_stNumber"
NUMBER = "http://openelis-global.org/pat_subjectNumber"
GUID  = "http://openelis-global.org/pat_guid"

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
        self.found_by_mrn: list[dict] = []
        self.in_pages: list[dict] = []      # what its pages know, its store or not
        self.store_gets_it = True

    def _servlet(self, req):
        if "/rest/" in req.url.path:
            return self._page(req, req.url.path.split("/")[-1])
        if req.method == "GET" and not req.url.path.endswith("/Patient"):
            [known] = [p for p in self.in_pages if p["guid"] == req.url.path.split("/")[-1]]
            return httpx.Response(200, json={
                "id": known["guid"], "gender": known["sex"], "birthDate": "1985-03-05",
                "name": [{"family": known["lastName"], "given": [known["firstName"]]}],
                "identifier": [{"system": GUID, "value": known["guid"]},
                               {"system": LINK, "value": known["stNumber"]}]})
        if req.method == "GET":
            return httpx.Response(200, json={"resourceType": "Bundle", "entry": [
                {"resource": p} for p in self.found_by_mrn]})
        self.methods.append(req.method)
        body = json.loads(req.content)
        self.written.append(body)
        if req.method == "PUT":
            if self.store_gets_it:
                self.patients.append(body)
            return httpx.Response(200 if "gender" in body else 500)
        if self.refuses or "gender" not in body:
            return httpx.Response(201)
        if self.store_gets_it:
            self.patients.append({**body, "id": "oe-new"})
        return httpx.Response(201, json={"resourceType": "Patient", "id": "oe-new"})

    def _page(self, req, name):
        if name in ("patient-search", "patient-search-results"):
            [(field, value)] = req.url.params.items()
            field = {"STNumber": "stNumber"}.get(field, field)
            found = sorted((p for p in self.in_pages if value in (p[field] or "")),
                           key=lambda p: p["lastName"])
            if name == "patient-search":
                return httpx.Response(200, json=[
                    {k: v for k, v in p.items() if v is not None} for p in found])
            return httpx.Response(200, json={"patientSearchResults": found[:100]})
        if name == "patient-details":
            return httpx.Response(200, json={"patientPK": req.url.params["patientID"],
                                             "birthDateForDisplay": "xx/xx/1985"})
        assert name == "PatientManagement"
        self.methods.append("page")
        form = json.loads(req.content)
        assert (form["lastName"], form["birthDateForDisplay"]) == ("Doe", "xx/xx/1985")
        [saved] = [p for p in self.in_pages if p["patientID"] == form["patientPK"]]
        if self.store_gets_it:
            self.patients.append({"id": saved["guid"], "identifier": [
                {"system": GUID, "value": saved["guid"]},
                {"system": LINK, "value": saved["stNumber"]}]})
        return httpx.Response(200)

    def _search(self, req):
        if "_id" in req.url.params:
            return httpx.Response(200, json={"entry": [
                {"resource": p} for p in self.patients if p["id"] == req.url.params["_id"]]})
        system, _, value = req.url.params["identifier"].partition("|")
        found = [p for p in self.patients
                 if {"system": system, "value": value} in p["identifier"]]
        return httpx.Response(200, json={"entry": [{"resource": p} for p in found]})


@pytest.fixture
def oe(client, keycloak, monkeypatch):
    from app.services import openelis
    monkeypatch.setattr(openelis, "asyncio", SimpleNamespace(sleep=AsyncMock()))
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
    assert body["identifier"] == [{"system": LINK, "value": "omrs-1"},
                                  {"system": NUMBER, "value": "100GEJ"}]
    assert body["name"] == POLLED["name"]


@pytest.mark.parametrize("identifiers,number", [
    ([{"use": "official", "value": "100GEJ"}, {"type": {"text": "Legacy ID"}, "value": "H-7/26"}],
     "H-7/26"),                                                     # the one of the hospital
    ([{"system": "urn:openhis:mrn", "value": "M-1"}], "M-1"),       # a patient of the MPI
    ([{"value": "100 GEJ"}], None),
    ([{"value": "N°12"}], None),
])
def test_the_laboratory_sees_the_hospital_number(oe, identifiers, number):
    """DEF-086. OpenELIS could not save an order for a patient whose number has
    other characters than letters, digits, - and /."""
    upsert({**POLLED, "identifier": identifiers})
    assert [i["value"] for i in oe.written[0]["identifier"] if i["system"] == NUMBER] == (
        [number] if number else [])


def test_mpi_patient_is_linked_by_its_openmrs_cross_reference(oe):
    mrn = {"system": "urn:openhis:mrn", "value": "100GEJ"}
    upsert({"resourceType": "Patient", "identifier": [
        mrn, {"system": "urn:openhis:openmrs", "value": "omrs-1"}]})
    assert {"system": LINK, "value": "omrs-1"} in oe.written[0]["identifier"]
    assert mrn in oe.written[0]["identifier"]


def test_patient_unknown_to_openmrs_gets_no_link(oe):
    patient = {"resourceType": "Patient", "gender": "female",
               "identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}]}
    upsert(patient)
    assert oe.written == [{**patient, "identifier": [
        *patient["identifier"], {"system": NUMBER, "value": "M-1"}]}]


@pytest.mark.parametrize("patient", [
    POLLED, {"identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}]}],
    ids=["from-openmrs", "from-the-mpi"])
def test_patient_without_a_sex_is_created(oe, patient):
    """DEF-069: OpenELIS fails on a patient that has no `gender`."""
    assert upsert(patient) == "oe-new"
    assert oe.written[0]["gender"] == "unknown"


def test_update_does_not_erase_the_sex_that_the_laboratory_knows(oe):
    """OpenELIS would replace it by "unknown". It answers 500 without a
    `gender`, and changes nothing."""
    oe.found_by_mrn = [{"id": "oe-1", "gender": "female"}]
    with pytest.raises(httpx.HTTPStatusError):
        upsert({"identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}]})
    assert "gender" not in oe.written[0]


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


# ── DEF-115: OpenELIS answers before its FHIR store has the patient ──────────

FROM_THE_MPI = {"identifier": [{"system": "urn:openhis:mrn", "value": "M-1"}],
                "name": [{"family": "Doe", "given": ["Jane"]}]}


def in_pages(patient_id, st="omrs-1", number="M-1", last="Doe", sex="female"):
    return {"patientID": patient_id, "guid": f"oe-{patient_id}", "stNumber": st,
            "subjectNumber": number, "firstName": "Jane", "lastName": last, "sex": sex}


@pytest.mark.parametrize("patient", [POLLED, FROM_THE_MPI], ids=["from-openmrs", "from-the-mpi"])
def test_a_patient_that_the_store_never_got_is_a_failure(oe, patient):
    """The hub took it for sent, and the laboratory got no order for this patient."""
    oe.store_gets_it = False
    with pytest.raises(RuntimeError, match="FHIR store"):
        upsert(patient)


@pytest.mark.parametrize("patient", [POLLED, FROM_THE_MPI], ids=["from-openmrs", "from-the-mpi"])
def test_the_next_try_does_not_create_the_patient_twice(oe, patient):
    oe.in_pages = [in_pages("7"), in_pages("8", "omrs-11", "M-11")]
    assert upsert(patient) == "oe-7"
    assert oe.methods == ["page"]


def test_a_short_number_that_many_others_contain(oe):
    """OpenELIS shows such a search by pages of 100."""
    others = [in_pages(str(n), None, f"17{n}", "Aba") for n in range(1000, 1150)]
    oe.in_pages = [*others, in_pages("7", number="17")]
    assert upsert({**FROM_THE_MPI, "identifier": [
        {"system": "urn:openhis:mrn", "value": "17"}]}) == "oe-7"
    assert oe.methods == ["page"]


def test_the_page_of_openelis_refuses_a_patient_without_a_sex(oe):
    """The update by FHIR takes it. The laboratory has nothing to lose: it has never
    been able to save this patient."""
    oe.in_pages = [in_pages("7", sex="unknown")]
    assert upsert(POLLED) == "oe-7"
    assert oe.methods == ["PUT"]
    [sent] = oe.written
    assert (sent["gender"], sent["birthDate"], sent["name"]) == (
        "unknown", "1985-03-05", POLLED["name"])
    assert {"system": LINK, "value": "omrs-1"} in sent["identifier"]


def test_the_number_of_another_patient(oe):
    """The laboratory may have typed it for someone else."""
    oe.in_pages = [in_pages("7", st=None, last="Smith")]
    assert upsert(FROM_THE_MPI) == "oe-new"
    assert oe.methods == ["POST"]


def test_openelis_has_the_patient_twice(oe):
    oe.in_pages = [in_pages("7"), in_pages("8")]
    with pytest.raises(LookupError):
        upsert(POLLED)
    assert oe.methods == []
