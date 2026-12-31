"""What leaves the AI controller for the integration-hub, and what it reads there (DEF-041)."""
import asyncio
import json
import os
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

HUB = "http://hub-test:8012"
RESULT = {"normal": False, "critical": True, "impression": "Pneumothorax",
          "findings": [{"description": "Small right pneumothorax", "location": "right"}]}


@pytest.fixture
def neighbours(fresh_db, monkeypatch):
    """The hub and Keycloak. The container of the pipeline is replaced by RESULT."""
    import hub
    import runner
    monkeypatch.setattr(hub, "HUB_URL", HUB)

    async def result(job_id: str) -> None:
        out = runner.Path(runner.JOBS_DATA_DIR) / job_id / "output"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(json.dumps(RESULT))
    monkeypatch.setattr(runner, "_prepare_input", result)
    monkeypatch.setattr(runner, "_run_container_sync", lambda _: ("cid", "ok", 0))
    with respx.mock(assert_all_called=False) as router:
        router.post(os.environ["KEYCLOAK_TOKEN_URL"]).mock(
            return_value=httpx.Response(200, json={"access_token": "ai-token", "expires_in": 300}))
        router.notice = router.post(f"{HUB}/api/events/ai-job-completed").mock(
            return_value=httpx.Response(200, json={"status": "queued"}))
        yield router


def add_job(job_id="job-1", pipeline="site-xray", image="site/xray:1", source="imaging", **more):
    from database import get_db
    values = {"id": job_id, "pipeline_id": pipeline, "source_type": source, **more}
    with get_db() as db:
        db.execute("INSERT OR IGNORE INTO pipelines (id,name,docker_image,version,source_type) "
                   "VALUES (?,?,?,'2.1',?)", (pipeline, pipeline, image, source))
        db.execute(f"INSERT INTO jobs ({','.join(values)}) VALUES ({','.join('?' * len(values))})",
                   (*values.values(),))


def job(client, job_id="job-1") -> dict:
    found = client.get(f"/api/jobs/{job_id}").json()
    return {**found, "result_summary": json.loads(found["result_summary"] or "{}")}


def told(neighbours) -> list[str]:
    return [json.loads(c.request.content)["job_id"] for c in neighbours.notice.calls]


# ── a completed job ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_hub_learns_that_a_job_is_completed(neighbours, client):
    import runner
    add_job()
    await runner.run_job("job-1")
    assert told(neighbours) == ["job-1"]
    assert neighbours.notice.calls[0].request.headers["Authorization"] == "Bearer ai-token"
    summary = job(client)["result_summary"]
    assert (summary["findings"], summary["pipeline_version"]) == (RESULT["findings"], "2.1")


@pytest.mark.parametrize("answer", [httpx.ConnectError("down"), httpx.Response(401), httpx.Response(503)])
@pytest.mark.asyncio
async def test_a_job_that_the_hub_could_not_take_is_announced_later_once(neighbours, client, answer):
    import hub
    import runner
    ok = neighbours.notice.return_value
    neighbours.notice.mock(**({"side_effect": answer} if isinstance(answer, Exception)
                              else {"return_value": answer}))
    for job_id in ("job-1", "job-2"):
        add_job(job_id)
        await runner.run_job(job_id)
    assert job(client)["status"] == "COMPLETED"
    neighbours.notice.reset()
    neighbours.notice.mock(return_value=ok, side_effect=None)
    await hub.notify_pending()
    await hub.notify_pending()
    assert told(neighbours) == ["job-1", "job-2"]


@pytest.mark.asyncio
async def test_a_failed_job_and_the_old_ones_are_not_announced(neighbours, monkeypatch):
    import hub
    import runner
    add_job("old", status="COMPLETED")
    add_job()
    monkeypatch.setattr(runner, "_run_container_sync", lambda _: ("cid", "boom", 1))
    await runner.run_job("job-1")
    await hub.notify_pending()
    assert told(neighbours) == []


@pytest.mark.parametrize("types, sent", [
    ('["report"]', ["report.dcm"]), ('["all"]', ["report.dcm", "mask.dcm"]), ('["segmentation"]', ["mask.dcm"])])
@pytest.mark.asyncio
async def test_a_failure_of_the_pacs_does_not_hold_the_result_back(neighbours, client, monkeypatch, types, sent):
    """DEF-107: the job was then marked as failed, and its result with it. "report" sent nothing, and
    "all" tried to send result.json, which is not an image."""
    import runner
    from database import get_db
    add_job(pipeline="site-xray", image="site/xray:1")
    with get_db() as db:
        rule = db.execute("INSERT INTO rules (pipeline_id,name,auto_saveback,saveback_types) "
                          "VALUES ('site-xray','back',1,?)", (types,)).lastrowid
        db.execute("UPDATE jobs SET rule_id=?", (rule,))

    def container(job_id):
        runner._register_artifact(job_id, "output", "structured_report", "report.dcm", "")
        runner._register_artifact(job_id, "output", "segmentation", "mask.dcm", "")
        return "cid", "ok", 0
    monkeypatch.setattr(runner, "_run_container_sync", container)
    save = AsyncMock(side_effect=RuntimeError("Orthanc"))
    monkeypatch.setattr(runner, "saveback_artifact", save)
    await runner.run_job("job-1")
    assert told(neighbours) == ["job-1"]
    assert job(client)["status"] == "COMPLETED"
    names = {a["id"]: a["filename"] for a in job(client)["artifacts"]}
    assert [names[c.args[1]] for c in save.call_args_list] == sent


# ── random findings ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("pipeline, image, demonstration", [
    ("poc-xray", "openhis/poc-xray:latest", True),
    ("chest-ai", "openhis/poc-xray:latest", True),      # the same image under another name
    ("poc-chest", "registry.site/poc-xray:1", True),    # copied to the registry of the site
    ("site-xray", "site/xray:1", False),
])
@pytest.mark.asyncio
async def test_a_result_says_whether_it_is_random(neighbours, client, pipeline, image, demonstration):
    import runner
    add_job(pipeline=pipeline, image=image)
    await runner.run_job("job-1")
    assert job(client)["result_summary"]["demonstration"] is demonstration


# ── the switch ────────────────────────────────────────────────────────────────

def test_nothing_goes_to_openmrs_until_an_administrator_says_so(client):
    add_job()
    assert job(client)["to_openmrs"] == 0
    assert client.patch("/api/pipelines/site-xray", json={"to_openmrs": 1}).status_code == 200
    assert job(client)["to_openmrs"] == 1


@pytest.mark.parametrize("pipeline, image, source", [
    ("poc-xray", "openhis/poc-xray:latest", "imaging"),
    ("chest-ai", "openhis/poc-xray:latest", "imaging"),
    ("site-risk", "site/risk:1", "lab_result"),
])
def test_a_demonstration_or_a_risk_score_never_goes_there(client, pipeline, image, source):
    add_job(pipeline=pipeline, image=image, source=source)
    r = client.patch(f"/api/pipelines/{pipeline}", json={"to_openmrs": 1})
    assert r.status_code == 422, r.text
    assert job(client)["to_openmrs"] == 0


def test_a_pipeline_that_goes_there_cannot_become_a_demonstration(client):
    add_job()
    client.patch("/api/pipelines/site-xray", json={"to_openmrs": 1})
    r = client.patch("/api/pipelines/site-xray", json={"docker_image": "openhis/poc-xray:latest"})
    assert r.status_code == 422
    assert client.patch("/api/pipelines/site-xray", json={
        "docker_image": "openhis/poc-xray:latest", "to_openmrs": 0}).status_code == 200


# ── laboratory results ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_laboratory_pipeline_gets_the_result_from_the_hub(neighbours, tmp_path, monkeypatch):
    import runner
    monkeypatch.setattr(runner, "JOBS_DATA_DIR", str(tmp_path))
    result = {"report_id": "LAB-1", "results": [{"code": "718-7", "value": "7.9", "unit": "g/dl"}]}
    asked = neighbours.get(f"{HUB}/api/context/lab-results/LAB-1").mock(
        return_value=httpx.Response(200, json=result))
    add_job(pipeline="site-risk", source="lab_result", event_source_id="LAB-1", event_payload="{}")
    await runner._prepare_clinical_input("job-1")
    given = json.loads((tmp_path / "job-1/input/input.json").read_text())
    assert given["payload"]["lab_result"] == result
    assert asked.calls[0].request.headers["Authorization"] == "Bearer ai-token"


@pytest.mark.parametrize("answer, reason", [
    (httpx.Response(409, json={"detail": "the laboratory is correcting this result"}), "correcting"),
    (httpx.Response(503, json={"detail": "ConnectError"}), "503"),
])
@pytest.mark.asyncio
async def test_a_pipeline_does_not_run_without_the_result(neighbours, client, monkeypatch, answer, reason):
    import runner
    run = AsyncMock()
    monkeypatch.setattr(runner, "_run_container_sync", run)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())      # between two tries
    neighbours.get(f"{HUB}/api/context/lab-results/LAB-1").mock(return_value=answer)
    add_job(pipeline="site-risk", source="lab_result", event_source_id="LAB-1", event_payload="{}")
    await runner.run_job("job-1")
    assert job(client)["status"] == "FAILED" and reason in job(client)["error"]
    run.assert_not_called()


@pytest.mark.asyncio
async def test_a_corrected_result_is_analysed_again(client, monkeypatch):
    import bus_consumer
    monkeypatch.setattr(bus_consumer, "_run_job_task", AsyncMock())
    client.post("/api/pipelines", json={"id": "site-risk", "name": "Risk", "docker_image": "site/risk:1",
                                        "source_type": "lab_result"})
    client.post("/api/rules", json={"pipeline_id": "site-risk", "name": "all", "auto_trigger": 1})
    for version in ("obs-1/1", "obs-1/1", "obs-1/2"):       # the bus can repeat an event
        await bus_consumer._handle_lab_result_ready(
            {"oe_id": "LAB-1", "subject": "Patient/oe-9", "version": version})
    assert len(client.get("/api/jobs").json()) == 2


def test_an_image_does_not_start_a_laboratory_pipeline(client, monkeypatch):
    """Its rule has no modality: it matched every image that Orthanc stores."""
    import main
    monkeypatch.setattr(main.oc, "get_instance_metadata", AsyncMock(return_value={"ParentSeries": "s-1"}))
    monkeypatch.setattr(main.oc, "get_series_metadata",
                        AsyncMock(return_value={"MainDicomTags": {"Modality": "MR"}}))
    client.post("/api/pipelines", json={"id": "site-risk", "name": "Risk", "docker_image": "site/risk:1",
                                        "source_type": "lab_result"})
    client.post("/api/rules", json={"pipeline_id": "site-risk", "name": "all", "auto_trigger": 1})
    r = client.post("/api/trigger-instance", json={"instance_id": "i-1"})
    assert r.json()["launched"] == 0
    assert client.get("/api/jobs").json() == []
