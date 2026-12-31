"""DEF-123: the imaging reports of a patient that OpenMRS merges stay in the record that is gone."""
import httpx
import pytest

AWA = {"name": [{"family": "Sow", "given": ["Awa"]}], "birthDate": "1990-02-01"}
FIRST = {"resourceType": "Patient", "id": "PAT-9", "identifier": [{"value": "MRN-9"}], **AWA}
KEPT = {"resourceType": "Patient", "id": "PAT-KEPT",
        "identifier": [{"value": "MRN-8"}, {"value": "MRN-9"}], **AWA}


@pytest.fixture
def ris(keycloak):
    """One exam reported, one that is not."""
    exam = {"mrn": "MRN-9", "patient_name": "Sow, Awa", "birth_date": "1990-02-01", "status": "COMPLETED"}
    report = {"id": 7, "order_id": 42, "status": "FINAL", "mrn": "MRN-9", "patient_name": "Sow, Awa",
              "birth_date": "1990-02-01", "radiologist": "r.test", "findings": "", "impression": "Nodule.",
              "finalized_at": "2026-12-25 10:00:00", "updated_at": "2026-12-25 10:00:00"}

    def answer(req):
        if ris.down:
            return httpx.Response(503)
        if req.url.path == "/api/orders":
            return httpx.Response(200, json=[] if req.url.params["mrn"] != "MRN-9" else [
                {"id": 42, "report_status": "FINAL", **exam}, {"id": 43, "report_status": "DRAFT", **exam}])
        assert req.url.path == "/api/reports/order/42"
        return httpx.Response(200, json=report)
    ris = keycloak.route(host="ris").mock(side_effect=answer)
    ris.down = False
    return ris


@pytest.fixture
def filed(world, start, ris):
    """A hub that has filed the report of Awa Sow, before the merge."""
    hub = start()
    see(world, FIRST)
    hub.poll()
    hub.run(hub.worker.delivery.deliver, "report-final", "42", {"order_id": 42})
    assert subjects(world) == ["Patient/PAT-9"]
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
    assert subjects(world) == ["Patient/PAT-KEPT"]
    assert len(filed.rows(event_type="patient_merged", resource_id="PAT-9", status="ok")) == 1

    before = ris.call_count
    filed.poll()
    assert ris.call_count == before                 # once is enough


def test_the_ris_was_down(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    ris.down = True
    filed.poll()
    assert subjects(world) == ["Patient/PAT-9"]
    assert filed.rows(event_type="merge_not_followed", status="failed")
    ris.down = False
    world.now += 60
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"]


def test_a_number_that_moved_is_not_a_merge(world, filed, ris):
    """It was given to PAT-9 by mistake: the report stays there."""
    world.gone["PAT-9"] = {"voided": False, "auditInfo": {}}
    see(world, KEPT)
    before = ris.call_count
    filed.poll()
    assert ris.call_count == before and subjects(world) == ["Patient/PAT-9"]
