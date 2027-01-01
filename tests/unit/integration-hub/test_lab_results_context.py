"""DEF-059: what the HL7 gateway gets to send a laboratory result out of the site.

The receiver has neither OpenELIS nor OpenMRS. What it is told must be complete
and certain, or the answer says why it is not.
"""
import asyncio
from datetime import datetime, timezone

import httpx
import pytest

NUMBER = "http://openelis-global.org/pat_subjectNumber"
ANSWER = {"coding": [{"system": "http://loinc.org", "code": "LA11882-0", "display": "Detected"},
                     {"system": "http://openelis-global.org/dictionary_entry",
                      "code": "Detected", "display": "Detected"}]}


def read(hub, report="LAB-1"):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.main.app),
                                     base_url="http://hub") as c:
            return await c.get(f"/api/context/lab-results/{report}")
    return asyncio.run(scenario())


def laboratory_patient(world, *identifiers, **fields):
    """A patient that OpenMRS does not have."""
    world.oe_patients[0] = {
        "resourceType": "Patient", "id": "oe-9", "meta": {"versionId": "1"},
        "name": [{"family": "Sow", "given": ["Awa"]}], "gender": "female",
        "birthDate": "1990-02-01", "identifier": list(identifiers), **fields}


def test_a_result_with_all_that_a_receiver_needs(world, start):
    world.patient = {**world.patient, "id": "PAT-9", "gender": "female", "birthDate": "1985-05-05",
                     "identifier": [{"use": "official", "value": "100GEJ"},
                                    {"type": {"text": "Legacy ID"}, "value": "H-7/26"}]}
    hub = start()
    r = read(hub)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "report_id": "LAB-1", "version": "obs-1/1",
        # The number of the hospital, not the id of the patient in OpenELIS.
        "patient": {"mrn": "H-7/26", "firstname": "B", "lastname": "A",
                    "birthdate": "1985-05-05", "sex": "female"},
        "specimen": {"number": "DEV01260000000000016-1", "type": "Whole Blood"},
        "results": [{"code": "718-7", "name": "HGB(Whole Blood)", "value": "7.9", "unit": "g/dl",
                     "date": "2026-12-27"}]}
    assert hub.rows(event_type="context_read", resource_id="LAB-1", status="ok")


def test_a_result_written_before_its_sample(world, start):
    """DEF-124: it left without the number of the laboratory, for good. OpenELIS writes both
    at the same moment: a sample that never comes does not hold the result back."""
    world.oe_reports["LAB-1"] = {
        **world.oe_reports["LAB-1"],
        "meta": {"lastUpdated": datetime.fromtimestamp(world.now, timezone.utc).isoformat()}}
    specimens, world.specimens = world.specimens, []
    hub = start()
    r = read(hub)
    assert r.status_code == 503 and "specimen" in r.json()["detail"]    # the gateway tries again

    world.now += 15
    world.specimens = specimens
    assert read(hub).json()["specimen"]["number"] == "DEV01260000000000016-1"

    world.specimens = []
    world.now += 600
    assert read(hub).json()["specimen"] == {"number": "", "type": ""}


def test_a_patient_that_openmrs_does_not_have(world, start):
    laboratory_patient(world, {"system": NUMBER, "value": "M-1"})
    assert read(start()).json()["patient"] == {
        "mrn": "M-1", "firstname": "Awa", "lastname": "Sow", "birthdate": "1990-02-01",
        "sex": "female"}


def test_a_site_without_openmrs(world, start, monkeypatch):
    """Its results are announced too: nothing else in the site reads them."""
    monkeypatch.setenv("OPENHIS_PROFILES", "laboratory")
    world.oe_patients[0]["identifier"].append({"system": NUMBER, "value": "M-1"})
    world.up.update(openmrs_read=False, openmrs_write=False)
    hub = start()
    for _ in range(2):
        hub.poll()
    assert hub.published == [
        ("lab_result.ready", {"oe_id": "LAB-1", "subject": "Patient/oe-9", "version": "obs-1/1"})]
    assert hub.rows(status="failed") == []
    assert read(hub).json()["patient"]["mrn"] == "M-1"


@pytest.mark.parametrize("value,unit,expected", [
    (ANSWER, None, ("Detected", "")),
    (85, "mg/l", ("85", "mg/l")),
    ("<0.5", None, ("<0.5", "g/dl")),
])
def test_a_value_is_given_as_the_laboratory_wrote_it(world, start, value, unit, expected):
    world.validate(value, unit=unit)
    [result] = read(start()).json()["results"]
    assert (result["value"], result["unit"]) == expected


def test_a_test_without_a_loinc_code_has_its_name(world, start):
    del world.results["obs-1"]["code"]["coding"][0]["code"]
    world.results["obs-1"]["code"]["coding"][0]["display"] = "A test without a code"
    [result] = read(start()).json()["results"]
    assert (result["code"], result["name"], result["unit"]) == (None, "A test without a code", "g/l")


def test_a_correction_has_another_version(world, start):
    hub = start()
    before = read(hub).json()["version"]
    world.validate("8.4", status="preliminary")
    r = read(hub)
    assert (r.status_code, "correcting" in r.json()["detail"]) == (409, True)
    world.validate("8.4")
    after = read(hub).json()
    assert after["version"] != before and after["results"][0]["value"] == "8.4"


def no_number(world):
    laboratory_patient(world)


def two_links(world):
    laboratory_patient(world, *({"system": "http://openelis-global.org/pat_stNumber", "value": v}
                                for v in ("PAT-9", "PAT-1")))


def gone(world):
    laboratory_patient(world, {"system": "http://openelis-global.org/pat_stNumber",
                               "value": "PAT-GONE"})


def no_unit(world):
    world.catalog = []


def no_result(world):
    world.validate("7.9", status="cancelled")


@pytest.mark.parametrize("doubt,reason", [
    (no_number, "no number"), (two_links, "several"), (gone, "OpenMRS no longer has"),
    (no_unit, "one unit"), (no_result, "no result")])
def test_what_is_not_certain_is_not_sent(world, start, doubt, reason):
    doubt(world)
    hub = start()
    r = read(hub)
    assert r.status_code == 422 and reason in r.json()["detail"], r.text
    [row] = hub.rows(event_type="context_read_failed", resource_id="LAB-1")
    assert reason in row["detail"]


@pytest.mark.parametrize("down", ["openelis", "openmrs_patient"])
def test_gone_and_not_readable_are_two_answers(world, start, down):
    hub = start()
    assert read(hub, "LAB-404").status_code == 404
    world.up[down] = False
    assert read(hub).status_code == 503
    # The gateway asks again until the end of the outage.
    assert hub.rows(event_type="context_read_failed") == []
