"""An AI result in the record of the right patient, and only a real one (DEF-041)."""
import json

import httpx
import pytest

RADIOLOGY_RESULTS = "1392".ljust(36, "A")
SUMMARY = {
    "demonstration": False, "pipeline_version": "2.1", "impression": "Pneumothorax.",
    "findings": [{"type": "pneumothorax", "description": "Small right pneumothorax",
                  "location": "right", "severity": "high", "confidence": 0.871}, "Rib fracture"]}


@pytest.fixture
def ai(world, keycloak):
    """The job that the AI controller gives. Change `ai.job` or `ai.summary`."""
    class AI:
        summary = {**SUMMARY}
        job = {"id": "job-1", "pipeline_id": "site-xray", "pipeline_name": "Chest AI",
               "patient_id": "MRN-1", "modality": "CR", "body_part": "CHEST", "study_uid": "1.2.3",
               "source_type": "imaging", "to_openmrs": 1, "finished_at": "2026-12-27T10:00:00+00:00"}
    world.concepts["text"] = [{"uuid": RADIOLOGY_RESULTS, "units": None, "decimals": True,
                               "datatype": {"name": "Text"}}]
    AI.read = keycloak.get("http://ai-controller:8000/api/jobs/job-1").mock(
        side_effect=lambda _: httpx.Response(
            200, json={**AI.job, "result_summary": AI.summary and json.dumps(AI.summary)}))
    return AI


def tell(hub):
    hub.run(hub.events._handle_ai_job, {"job_id": "job-1"})


def test_a_result_is_filed_as_a_text_that_says_what_it_is(world, start, ai):
    hub = start()
    tell(hub)
    [filed] = world.values.values()
    assert ai.read.calls[0].request.headers["Authorization"] == "Bearer hub-token"
    assert filed["status"] == "preliminary"
    assert filed["subject"] == {"reference": "Patient/PAT-1"}       # not the MRN
    assert filed["code"]["coding"] == [{"code": RADIOLOGY_RESULTS}]
    assert filed["effectiveDateTime"] == "2026-12-27T10:00:00+00:00"
    assert filed["valueString"] == (
        "AI RESULT - NOT REVIEWED BY A RADIOLOGIST\n"
        "Pipeline: Chest AI 2.1\n"
        "Images: CR CHEST, study 1.2.3\n\n"
        "Pneumothorax.\n"
        "- Small right pneumothorax (right, high, confidence 87%)\n"
        "- Rib fracture")
    assert [e["status"] for e in hub.rows(event_type="fhir_pushed")] == ["ok"]
    assert hub.published[-1] == ("ai.result.ready", {
        "job_id": "job-1", "pipeline_id": "site-xray", "patient_id": "MRN-1"})


@pytest.mark.parametrize("summary", [
    {**SUMMARY, "demonstration": True},
    {k: v for k, v in SUMMARY.items() if k != "demonstration"},     # a job of an older version
    None,                                                           # a job that is not completed
])
def test_random_findings_go_no_further(world, start, ai, summary):
    ai.summary = summary
    hub = start()
    tell(hub)
    assert world.values == {} and hub.topics() == []
    assert [e["status"] for e in hub.rows(resource_id="job-1")] == ["not_supported"]
    world.now += 1000
    hub.run(hub.worker.delivery.drain)
    assert ai.read.call_count == 1


def test_a_pipeline_that_is_not_switched_on_is_only_announced(world, start, ai):
    ai.job = {**ai.job, "to_openmrs": 0}
    hub = start()
    tell(hub)
    assert world.values == {} and hub.topics() == ["ai.result.ready"]
    assert hub.rows(status="not_supported") == []       # nothing was attempted


def test_the_result_of_an_unknown_patient_waits(world, start, ai):
    world.recent = []
    hub = start()
    tell(hub)
    assert world.values == {}
    [row] = hub.rows(event_type="fhir_push_failed")
    assert row["status"] == "failed" and "patient" in row["detail"]
    world.recent = ["PAT-1"]
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    assert len(world.values) == 1


def test_an_event_that_comes_again_does_not_file_the_result_twice(world, start, ai):
    world.up["openmrs_write"] = False
    hub = start()
    tell(hub)
    world.up["openmrs_write"] = True
    tell(hub)
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    assert len(world.values) == 1
    tell(start())
    assert len(world.values) == 1


def test_a_pipeline_switched_off_in_the_meantime_sends_nothing(world, start, ai):
    world.up["openmrs_write"] = False
    hub = start()
    tell(hub)
    ai.job = {**ai.job, "to_openmrs": 0}
    world.up["openmrs_write"] = True
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    assert world.values == {}


def test_a_result_that_says_nothing_is_not_filed(world, start, ai):
    ai.summary = {**SUMMARY, "impression": "", "findings": []}
    hub = start()
    tell(hub)
    assert world.values == {}
    assert [e["status"] for e in hub.rows(direction="hub→omrs")] == ["not_supported"]
