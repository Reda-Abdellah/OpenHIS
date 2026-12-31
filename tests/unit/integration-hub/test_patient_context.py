"""DEF-043: what the patient portal reads about one patient, through the hub.

The worst failure is to answer with the record of somebody else, the second
worst is an empty list when something could not be read. Both must be errors.
"""
import json
from datetime import datetime, timezone

import httpx
import pytest

OMRS  = "http://openmrs-hub-test:9998/openmrs/ws/fhir2/R4"
STORE = "http://oe-fhir-store:8080/fhir"
OE    = "http://openelis-hub-test:9998/OpenELIS-Global"
RIS   = "http://ris:8002/api"
BOOK  = "http://openmrs-hub-test:9998/openmrs/ws/rest/v1/appointments/search"
LINK  = "http://openelis-global.org/pat_stNumber"

LAB     = "/api/context/patients/omrs-1/lab-reports"
IMAGING = "/api/context/patients/omrs-1/imaging"
APPOINTMENTS = "/api/context/patients/omrs-1/appointments"

FAILURES = {
    "500": {"return_value": httpx.Response(500)},
    "403": {"return_value": httpx.Response(403)},
    "404": {"return_value": httpx.Response(404)},
    "sso-redirect": {"return_value": httpx.Response(302, headers={"Location": "/login"})},
    "html": {"return_value": httpx.Response(200, text="<html>login</html>")},
    "timeout": {"side_effect": httpx.ReadTimeout("slow")},
    "unreachable": {"side_effect": httpx.ConnectError("down")},
}


def bundle(*resources):
    return httpx.Response(200, json={"entry": [{"resource": r} for r in resources]})


def oe_patient(oe_id="oe-1", openmrs_id="omrs-1", **fields):
    return {"resourceType": "Patient", "id": oe_id,
            "identifier": [{"system": LINK, "value": openmrs_id}], **fields}


def lab_report(rid, status="final", oe_id="oe-1", **fields):
    """A DiagnosticReport as OpenELIS writes it: no date, no text, no conclusion."""
    return {"resourceType": "DiagnosticReport", "id": rid, "status": status,
            "subject": {"reference": f"Patient/{oe_id}"},
            "code": {"coding": [{"system": "http://loinc.org", "code": "718-7",
                                 "display": "Hemoglobin"}]}, **fields}


def order(oid, mrn="100GEJ", report_status="FINAL", **fields):
    return {"id": oid, "mrn": mrn, "status": "COMPLETED", "modality": "CT",
            "body_part": "CHEST", "accession_number": f"ACC-{oid}",
            "created_at": "2026-12-01 10:00:00", "updated_at": "2026-12-02 10:00:00",
            "patient_name": "Doe, Jane", "clinical_info": "for the staff only",
            "report_status": report_status, **fields}


def report(mrn="100GEJ", status="FINAL", **fields):
    return {"mrn": mrn, "status": status, "impression": "Normal.",
            "recommendation": "None.", "finalized_at": "2026-12-02 10:00:00",
            "findings": "for the staff only", "radiologist": "Ann Lee (alee)",
            "addenda": [], **fields}


@pytest.fixture
def up(client, keycloak):
    """The systems around the hub, holding one patient and nothing about them."""
    def by_identifier(req):
        value = req.url.params["identifier"]
        return bundle(*([{"resourceType": "Patient", "id": "omrs-1"}]
                        if value in ("100GEJ", "OLD-7") else []))

    return {
        "openmrs": keycloak.get(f"{OMRS}/Patient/omrs-1").respond(json={
            "resourceType": "Patient", "id": "omrs-1",
            "identifier": [{"value": "100GEJ"}]}),
        "openmrs_search": keycloak.get(f"{OMRS}/Patient").mock(side_effect=by_identifier),
        "store_patient": keycloak.get(f"{STORE}/Patient").mock(return_value=bundle(oe_patient())),
        "oe_pages": keycloak.get(f"{OE}/rest/patient-search").respond(json=[]),
        "store_reports": keycloak.get(f"{STORE}/DiagnosticReport").mock(return_value=bundle()),
        "ris_orders": keycloak.get(f"{RIS}/orders").respond(json=[]),
        "book": keycloak.post(BOOK).respond(json=[]),
        "ris_report": keycloak.get(f"{RIS}/reports/order/1").respond(json=report()),
    }


def audit_rows(client):
    return [(e["resource_type"], e["resource_id"], e["direction"], e["status"])
            for e in client.get("/api/audit").json()["events"]
            if e["event_type"].startswith("context_read")]


# ── lab reports ──────────────────────────────────────────────────────────────

def test_final_lab_reports_of_the_patient(client, up):
    up["store_reports"].mock(return_value=bundle(
        lab_report("dr-1", result=[{"reference": "Observation/ob-1"},
                                   {"reference": "Observation/ob-2"}]),
        lab_report("dr-2", "preliminary"),
        lab_report("dr-3", issued="2026-12-20T08:00:00Z", conclusion="Normal",
                   code={"text": "Blood count"}),
        {"resourceType": "Observation", "id": "ob-1", "issued": "2026-12-19T08:00:00Z"},
        {"resourceType": "Observation", "id": "ob-2", "issued": "2026-12-19T09:00:00Z"}))

    r = client.get(LAB)

    assert r.status_code == 200, r.text
    assert r.json() == {"pending": 1, "reports": [
        {"id": "dr-1", "status": "final", "issued": "2026-12-19T09:00:00Z",
         "code": "Hemoglobin", "conclusion": None},
        {"id": "dr-3", "status": "final", "issued": "2026-12-20T08:00:00Z",
         "code": "Blood count", "conclusion": "Normal"}]}
    # OpenELIS knows the patient under its own id, not the one of OpenMRS.
    assert up["store_patient"].calls[0].request.url.params["identifier"] == f"{LINK}|omrs-1"
    assert up["store_reports"].calls[0].request.url.params["patient"] == "oe-1"
    assert audit_rows(client) == [("Patient", "omrs-1", "oe→hub", "ok")]


def test_lab_report_without_name_or_result_is_still_listed(client, up):
    bare = lab_report("dr-1")
    del bare["code"]
    up["store_reports"].mock(return_value=bundle(bare))
    assert client.get(LAB).json()["reports"] == [
        {"id": "dr-1", "status": "final", "issued": None, "code": None, "conclusion": None}]


def test_no_lab_report_yet(client, up):
    r = client.get(LAB)
    assert (r.status_code, r.json()) == (200, {"reports": [], "pending": 0})


@pytest.mark.parametrize("found", [
    pytest.param([], id="not-linked"),
    pytest.param([oe_patient(), oe_patient("oe-2")], id="two-records"),
    pytest.param([oe_patient(openmrs_id="omrs-2")], id="another-patient"),
    # Merged with another record, or deleted, by the laboratory.
    pytest.param([oe_patient(active=False)], id="inactive"),
])
def test_uncertain_openelis_patient_is_an_error(client, up, found):
    up["store_patient"].mock(return_value=bundle(*found))
    assert client.get(LAB).status_code == 409
    assert not up["store_reports"].called
    assert audit_rows(client) == [("Patient", "omrs-1", "oe→hub", "failed")]


def test_a_lab_report_of_somebody_else_is_never_returned(client, up):
    up["store_reports"].mock(return_value=bundle(
        lab_report("dr-1"), lab_report("dr-2", oe_id="oe-2")))
    r = client.get(LAB)
    assert r.status_code == 409
    assert "dr-" not in r.text


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("source", ["store_patient", "store_reports"])
def test_unreadable_lab_reports_are_not_an_empty_list(client, up, source, failure):
    up[source].mock(**FAILURES[failure])
    assert client.get(LAB).status_code == 503
    assert audit_rows(client) == [("Patient", "omrs-1", "oe→hub", "failed")]


# ── appointments ─────────────────────────────────────────────────────────────

def appointment(uid, start, patient="omrs-1", **fields):
    """As the appointment book of OpenMRS gives it: times in milliseconds."""
    return {"uuid": uid, "startDateTime": start, "status": "Scheduled", "location": None,
            "service": {"name": "General Medicine service"}, "comments": "for the staff only",
            "patient": {"uuid": patient, "name": "Jane Doe"}, **fields}


def test_the_appointments_of_the_patient_soonest_first(client, up):
    """DEF-110: the portal showed the records of the visits instead."""
    up["book"].respond(json=[
        appointment("a-2", 1_799_174_365_000, status="Cancelled", location={"name": "Ward 2"}),
        appointment("a-1", 1_799_001_565_000)])
    r = client.get(APPOINTMENTS)
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"id": "a-1", "date": "2027-01-03T18:39:25+00:00", "status": "Scheduled",
         "service": "General Medicine service", "location": None},
        {"id": "a-2", "date": "2027-01-05T18:39:25+00:00", "status": "Cancelled",
         "service": "General Medicine service", "location": "Ward 2"}]
    asked = json.loads(up["book"].calls[0].request.content)
    assert asked["patientUuid"] == "omrs-1"
    assert datetime.fromisoformat(asked["startDate"]) < datetime.now(timezone.utc)
    assert audit_rows(client) == [("Patient", "omrs-1", "omrs→hub", "ok")]


def test_an_appointment_of_somebody_else_is_never_returned(client, up):
    up["book"].respond(json=[appointment("a-1", 1_799_001_565_000),
                             appointment("a-2", 1_799_001_565_000, patient="omrs-2")])
    r = client.get(APPOINTMENTS)
    assert r.status_code == 409 and "a-" not in r.text.replace("appointments", "")


@pytest.mark.parametrize("failure", FAILURES)
def test_unreadable_appointments_are_not_an_empty_list(client, up, failure):
    up["book"].mock(**FAILURES[failure])
    assert client.get(APPOINTMENTS).status_code == 503
    assert audit_rows(client) == [("Patient", "omrs-1", "omrs→hub", "failed")]


# ── imaging ──────────────────────────────────────────────────────────────────

def test_completed_imaging_orders_with_their_report(client, up):
    up["ris_orders"].respond(json=[order(1), order(2, report_status=None),
                                   order(3, report_status="PRELIMINARY")])

    r = client.get(IMAGING)

    assert r.status_code == 200, r.text
    shown = {"modality": "CT", "body_part": "CHEST", "status": "COMPLETED",
             "created_at": "2026-12-01 10:00:00", "updated_at": "2026-12-02 10:00:00"}
    assert r.json() == [
        {"id": 1, "accession_number": "ACC-1", **shown,
         "report": {"status": "FINAL", "impression": "Normal.", "recommendation": "None.",
                    "finalized_at": "2026-12-02 10:00:00"}},
        # Not a word of a report that is still being written.
        {"id": 2, "accession_number": "ACC-2", **shown},
        {"id": 3, "accession_number": "ACC-3", **shown}]
    asked = up["ris_orders"].calls[0].request
    assert dict(asked.url.params) == {"mrn": "100GEJ", "status": "COMPLETED"}
    assert asked.headers["authorization"] == "Bearer hub-token"
    assert audit_rows(client) == [("Patient", "omrs-1", "ris→hub", "ok")]


def test_corrected_report_is_shown_with_its_addenda(client, up):
    text = "Normal.\n\n--- ADDENDUM 2026-12-03 - Ann Lee (alee) ---\nSmall fracture."
    up["ris_orders"].respond(json=[order(1, report_status="ADDENDUM")])
    up["ris_report"].respond(json=report(status="ADDENDUM", impression=text))
    [shown] = client.get(IMAGING).json()
    assert (shown["report"]["status"], shown["report"]["impression"]) == ("ADDENDUM", text)


@pytest.mark.parametrize("values, ids", [
    (["100GEJ", "OLD-7"], [2]),
    (["OLD-7", "OLD-7"], [2]),      # same value under two identifier types
    ([], [3]),                      # the RIS then uses the OpenMRS id
])
def test_every_identifier_of_the_patient_is_looked_up(client, up, values, ids):
    """The RIS files a patient under one of them, not always the sign-in MRN."""
    up["openmrs"].respond(json={"resourceType": "Patient", "id": "omrs-1", "identifier": [
        {"type": {"text": "no value"}}, *({"value": v} for v in values)]})
    up["ris_orders"].mock(side_effect=lambda req: httpx.Response(200, json={
        "OLD-7": [order(2, "OLD-7", None)], "omrs-1": [order(3, "omrs-1", None)],
    }.get(req.url.params["mrn"], [])))
    assert [o["id"] for o in client.get(IMAGING).json()] == ids


@pytest.mark.parametrize("owners", [["omrs-1", "omrs-2"], ["omrs-2"], []],
                         ids=["shared", "of-another", "of-nobody"])
def test_uncertain_mrn_is_an_error(client, up, owners):
    up["openmrs_search"].mock(return_value=bundle(
        *({"resourceType": "Patient", "id": o} for o in owners)))
    assert client.get(IMAGING).status_code == 409
    assert not up["ris_orders"].called
    assert audit_rows(client) == [("Patient", "omrs-1", "ris→hub", "failed")]


def test_an_order_of_somebody_else_is_never_returned(client, up):
    """A RIS older than the `mrn` filter ignores it and lists everybody."""
    up["ris_orders"].respond(json=[order(1), order(2, "100ZZZ")])
    r = client.get(IMAGING)
    assert r.status_code == 409
    assert "ACC-" not in r.text


def test_an_exam_of_the_former_holder_of_the_number_is_not_shown(client, up, keycloak):
    """DEF-116: the RIS keeps the number of the day of the order. Someone else had it then.
    When the order was deleted in OpenMRS, the exam must be hers for certain."""
    keycloak.get(url__regex=rf"{OMRS}/ServiceRequest/.*").mock(side_effect=lambda req: {
        "ORDER-1": httpx.Response(200, json={"subject": {"reference": "Patient/omrs-1"}}),
        "ORDER-2": httpx.Response(200, json={"subject": {"reference": "Patient/omrs-2"}}),
    }.get(req.url.path.split("/")[-1], httpx.Response(410)))
    up["openmrs"].respond(json={"resourceType": "Patient", "id": "omrs-1", "birthDate": "1985-05-05",
                                "name": [{"family": "Doe", "given": ["Jane"]}],
                                "identifier": [{"value": "100GEJ"}]})
    up["ris_orders"].respond(json=[
        order(n, report_status=None, **fields) for n, fields in enumerate([
            {"openmrs_order_id": "ORDER-1"}, {"openmrs_order_id": "ORDER-2"},
            {"openmrs_order_id": "ORDER-DELETED"}, {"birth_date": "1985-05-05"},
            {"patient_name": "Durand, Paul", "birth_date": "1950-01-01"},
            {"patient_name": "Durand, Paul"},
            {"openmrs_order_id": "ORDER-DELETED", "patient_name": "Roe, Jane"}])])
    assert [o["id"] for o in client.get(IMAGING).json()] == [0, 2, 3]


def test_a_report_of_somebody_else_is_never_returned(client, up):
    up["ris_orders"].respond(json=[order(1)])
    up["ris_report"].respond(json=report(mrn="100ZZZ"))
    assert client.get(IMAGING).status_code == 409


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("source", ["openmrs", "openmrs_search", "ris_orders", "ris_report"])
def test_unreadable_imaging_is_not_an_empty_list(client, up, source, failure):
    up["ris_orders"].respond(json=[order(1)])
    up[source].mock(**FAILURES[failure])
    assert client.get(IMAGING).status_code == 503
    assert audit_rows(client) == [("Patient", "omrs-1", "ris→hub", "failed")]


@pytest.mark.parametrize("bad", ["a,b", "a|b", "a%2Fb", "a?b=c"])
def test_patient_id_cannot_alter_the_upstream_query(client, up, bad):
    for tail in ("lab-reports", "imaging"):
        r = client.get(f"/api/context/patients/{bad.replace('?', '%3F')}/{tail}")
        assert r.status_code in (404, 422)
    assert not up["store_patient"].called and not up["openmrs"].called
