"""DEF-123: the imaging reports of a patient that OpenMRS merges stay in the record that is gone.
DEF-127: the MPI did not know of the merge."""
import httpx
import pytest

AWA = {"name": [{"family": "Sow", "given": ["Awa"]}], "birthDate": "1990-02-01"}
FIRST = {"resourceType": "Patient", "id": "PAT-9", "identifier": [{"value": "MRN-9"}], **AWA}
KEPT = {"resourceType": "Patient", "id": "PAT-KEPT",
        "identifier": [{"value": "MRN-8"}, {"value": "MRN-9"}, {"value": "HOSP-9"}], **AWA}
LAST = {"resourceType": "Patient", "id": "PAT-LAST",
        "identifier": [{"value": "MRN-7"}, *KEPT["identifier"]], **AWA}


@pytest.fixture
def ris(keycloak):
    """Two exams reported, under two numbers of one patient, and one that is not."""
    who = {"patient_name": "Sow, Awa", "birth_date": "1990-02-01"}
    exams = [{"id": 41, "mrn": "HOSP-9", "report_status": "FINAL"}, {"id": 42, "mrn": "MRN-9", "report_status": "FINAL"},
             {"id": 43, "mrn": "MRN-9", "report_status": "DRAFT"}]

    def answer(req):
        if ris.down:
            return httpx.Response(503)
        if req.url.path == "/api/orders":
            return httpx.Response(200, json=[
                {**e, **who, "status": "COMPLETED"} for e in exams if e["mrn"] == req.url.params["mrn"]])
        [exam] = [e for e in exams if req.url.path == f"/api/reports/order/{e['id']}"]
        assert exam["report_status"] == "FINAL"
        return httpx.Response(200, json={
            "id": exam["id"] + 100, "order_id": exam["id"], "status": "FINAL", "mrn": exam["mrn"], **who,
            "radiologist": "r.test", "findings": "", "impression": f"Report of {exam['id']}.",
            "finalized_at": "2026-12-25 10:00:00", "updated_at": "2026-12-25 10:00:00"})
    ris = keycloak.route(host="ris").mock(side_effect=answer)
    ris.down = False
    return ris


@pytest.fixture
def filed(world, start, ris):
    """A hub that has filed the reports of Awa Sow, before the merge."""
    hub = start()
    for order, number in ((42, "MRN-9"), (41, "HOSP-9")):       # the hospital gave her another one
        see(world, {**FIRST, "identifier": [{"value": number}]})
        hub.poll()
        hub.run(hub.worker.delivery.deliver, "report-final", str(order), {"order_id": order})
    assert subjects(world) == ["Patient/PAT-9"] * 2
    return hub


def see(world, patient):
    """What the next poll lists."""
    world.patient, world.recent = patient, [patient["id"]]
    world.now += 60


def subjects(world):
    return [r["subject"]["reference"] for r in world.reports if r.get("conclusion")]


def test_they_follow_the_patient(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2
    rows = filed.rows(event_type="patient_merged", resource_id="PAT-9 into PAT-KEPT", status="ok")
    assert sorted(r["direction"] for r in rows) == ["omrs→hub", "omrs→mpi"]

    before = ris.call_count
    filed.poll()
    assert ris.call_count == before                 # once is enough


@pytest.mark.parametrize("seen_between", [True, False])
def test_the_record_that_was_kept_is_merged_too(world, filed, seen_between):
    world.merge(KEPT)
    if seen_between:
        see(world, KEPT)
        filed.poll()
    world.merge(LAST, "Merged with patient #7", 7, gone="PAT-KEPT")
    see(world, LAST)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-LAST"] * 2


def test_the_ris_was_down(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    ris.down = True
    filed.poll()
    assert subjects(world) == ["Patient/PAT-9"] * 2
    assert filed.rows(event_type="merge_not_followed", status="failed")
    ris.down = False
    world.now += 60
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2


def test_a_number_that_moved_is_not_a_merge(world, filed, ris):
    """It was given to PAT-9 by mistake: the report stays there."""
    world.gone["PAT-9"] = {"voided": False, "auditInfo": {}}
    see(world, KEPT)
    before = ris.call_count
    filed.poll()
    assert ris.call_count == before and subjects(world) == ["Patient/PAT-9"] * 2


def told_to_the_mpi(hub):
    return [p for t, p in hub.published if t == "patient.merge_seen"]


def test_the_mpi_is_told_once(world, filed):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    filed.poll()
    assert told_to_the_mpi(filed) == [{"surviving_omrs_id": "PAT-KEPT", "retired_omrs_id": "PAT-9"}]


def test_the_mpi_is_told_on_a_site_without_imaging(world, filed, ris, monkeypatch):
    monkeypatch.setattr(filed.worker, "is_deployed", lambda profile: profile == "emr")
    world.merge(KEPT)
    see(world, KEPT)
    before = ris.call_count
    filed.poll()
    assert len(told_to_the_mpi(filed)) == 1
    assert ris.call_count == before and not filed.rows(event_type="merge_not_followed")
