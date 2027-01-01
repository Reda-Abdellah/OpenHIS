"""DEF-016 — an item that could not be delivered is retried until it is
delivered, or recorded as failed; the audit log never claims a write that did
not happen.

Everything goes through the real poll cycle or the real webhook routes, in the
`world` of conftest.py.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

ALL_WRITES = ["odoo:res.partner", "openelis:Patient", "openelis:ServiceRequest",
              "openmrs:DiagnosticReport", "openmrs:Observation"]


def test_everything_is_delivered_once_after_an_outage(world, start):
    hub = start()
    world.up.update(openelis=False, openmrs_write=False, odoo=False)
    hub.poll()
    assert world.writes == []
    assert hub.rows(status="ok") == []
    assert {(e["resource_id"], e["direction"]) for e in hub.rows(status="failed")} == {
        ("PAT-1", "omrs→oe"), ("PAT-1", "omrs→odoo"),
        ("ORDER-1", "omrs→oe"), ("LAB-1", "oe→omrs")}

    world.up.update(openelis=True, openmrs_write=True, odoo=True)
    world.now += 20
    hub.poll()
    hub.poll()
    assert sorted(world.writes) == ALL_WRITES
    assert {(e["resource_id"], e["direction"]) for e in hub.rows(status="ok")} == {
        ("PAT-1", "omrs→oe"), ("PAT-1", "omrs→odoo"),
        ("ORDER-1", "omrs→oe"), ("LAB-1", "oe→omrs")}


def test_a_retried_delivery_publishes_its_event(world, start):
    hub = start()
    world.up.update(openelis=False, openmrs_write=False)
    hub.poll()
    assert "lab_order.routed" not in hub.topics()
    # The HL7 gateway does not wait for OpenMRS either (DEF-059).
    assert hub.topics().count("lab_result.ready") == 1
    # The MPI must not wait for OpenELIS to learn about the patient.
    assert [p["oe_id"] for t, p in hub.published if t == "patient.registered"] == [None]

    world.up.update(openelis=True, openmrs_write=True)
    world.now += 20
    hub.poll()
    assert hub.topics().count("lab_order.routed") == 1
    assert hub.topics().count("lab_result.ready") == 1
    assert [p["oe_id"] for t, p in hub.published if t == "patient.registered"] == [None, "oe-1"]


def test_retry_waits_for_its_backoff_and_does_not_repeat_other_targets(world, start):
    hub = start()
    world.up["odoo"] = False
    hub.poll()
    hub.poll()
    assert len(hub.rows(direction="omrs→odoo")) == 1, "tried again before the back-off"
    world.up["odoo"] = True
    world.now += 20
    hub.poll()
    assert sorted(world.writes) == ALL_WRITES


def test_pending_retries_survive_a_restart(world, start):
    world.up["openelis"] = False
    start().poll()
    world.up["openelis"] = True
    world.now += 20
    start().poll()
    assert sorted(world.writes) == ALL_WRITES


def _let_pass(hub, world, hours: float) -> None:
    end = world.now + hours * 3600
    while world.now < end:
        hub.poll()
        world.now += 900


def test_an_outage_of_a_night_needs_nobody(world, start):
    """DEF-093: the hub gave up after 8 minutes, until an administrator asked."""
    hub = start()
    world.up.update(openelis=False, openmrs_write=False, odoo=False)
    _let_pass(hub, world, hours=10)
    assert world.writes == []
    rows = hub.rows(resource_id="LAB-1")
    assert rows[0]["event_type"] == "retry_continues"
    assert len(rows) == 6, "one first failure, then five retries, then silence"

    world.up.update(openelis=True, openmrs_write=True, odoo=True)
    _let_pass(hub, world, hours=1.1)
    assert sorted(world.writes) == ALL_WRITES


def test_a_long_queue_does_not_hold_up_new_orders(world, start, monkeypatch):
    """DEF-105: a cycle tried the whole queue, 34 s for 115 items, before it looked at new orders."""
    hub = start()
    world.up.update(openelis=False, openmrs_write=False, odoo=False)
    hub.poll()
    world.now += 20
    deliver, tried = hub.worker.delivery.deliver, []

    async def slow(*item, **kwargs):
        tried.append(item[1])
        world.now += 15
        return await deliver(*item, **kwargs)
    monkeypatch.setattr(hub.worker.delivery, "deliver", slow)
    assert hub.poll()["waiting"] == 2
    assert len(tried) == 2
    hub.poll()
    assert sorted(tried[:4]) == ["LAB-1", "ORDER-1", "PAT-1", "PAT-1"], "the next cycle goes on with the oldest"


@pytest.mark.parametrize("waiting, pause", [(0, 60), (3, 1)])
def test_the_next_cycle_comes_at_once_when_the_queue_is_long(start, monkeypatch, waiting, pause):
    worker = start().worker
    monkeypatch.setattr(worker, "POLL_INTERVAL_S", 60)

    async def cycle():
        return {"patients": 0, "orders": 0, "results": 0, "waiting": waiting}

    async def sleep(seconds):
        assert seconds == pause
        raise asyncio.CancelledError
    monkeypatch.setattr(worker, "poll_once", cycle)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.poll_loop())


def test_rejected_item_is_recorded_as_failed_and_can_be_sent_again(world, start):
    hub = start()
    world.up["openmrs_write"] = False
    world.status = 422
    _let_pass(hub, world, hours=3)

    lab = hub.rows(resource_id="LAB-1")
    assert [e["event_type"] for e in lab][:1] == ["retry_continues"]
    assert {e["status"] for e in lab} == {"failed", "retry_scheduled"}
    assert "HTTP 422" in lab[0]["detail"]

    # An admin's manual sync does not wait for the next attempt.
    world.up["openmrs_write"] = True
    hub.poll()
    assert "openmrs:DiagnosticReport" not in world.writes
    hub.poll(True)
    assert world.writes.count("openmrs:DiagnosticReport") == 1


def test_an_item_refused_for_a_week_waits_for_an_admin(world, start, monkeypatch):
    hub = start()
    world.up["openmrs_write"] = False
    monkeypatch.setattr(hub.worker.delivery, "MAX_RETRY_ATTEMPTS", 12)     # a shorter week
    _let_pass(hub, world, hours=8)
    lab = hub.rows(resource_id="LAB-1")
    assert [e["event_type"] for e in lab][:2] == ["retry_exhausted", "retry_continues"]

    world.up["openmrs_write"] = True
    _let_pass(hub, world, hours=3)
    assert "openmrs:DiagnosticReport" not in world.writes
    hub.poll(True)
    assert world.writes.count("openmrs:DiagnosticReport") == 1


def test_manual_trigger_sends_failed_items_again(client, monkeypatch):
    import app.routers.feed as feed
    calls = []

    async def fake_poll(*args, **kwargs):
        calls.append((args, kwargs))
    monkeypatch.setattr(feed, "poll_once", fake_poll)
    assert client.post("/api/atomfeed/trigger").json() == {"status": "triggered"}
    assert calls == [((), {"requeue_failed": True})]


def test_queue_depth_is_reported(client, keycloak):
    keycloak.route().mock(side_effect=httpx.ConnectError("down"))
    client.post("/api/events/dicom-stored", json={"instanceId": "i-1"})
    assert client.get("/api/audit").json()["retry_queue_depth"] == 1


def test_concurrent_cycles_do_not_deliver_twice(world, start):
    """The manual trigger can overlap the background loop."""
    hub = start()

    async def both():
        await asyncio.gather(hub.worker.poll_once(), hub.worker.poll_once())
    hub.run(both)
    assert sorted(world.writes) == ALL_WRITES


def test_nothing_is_retried_while_redis_cannot_remember_it(world, start):
    """Delivered but not marked means delivered again at the next cycle."""
    hub = start()
    world.up["openmrs_write"] = False
    hub.poll()
    world.up["openmrs_write"] = True
    world.now += 20
    world.redis_server.connected = False
    hub.poll()
    assert "openmrs:DiagnosticReport" not in world.writes
    world.redis_server.connected = True
    hub.poll()
    hub.poll()
    assert world.writes.count("openmrs:DiagnosticReport") == 1


def test_a_failing_source_does_not_stop_the_others(world, start):
    hub = start()
    world.up["openmrs_read"] = False
    hub.poll()
    hub.poll()
    assert world.writes == ["openmrs:Observation", "openmrs:DiagnosticReport"]
    # Said once per outage and per source, not at every cycle.
    assert sorted(e["resource_type"] for e in hub.rows(event_type="poll_error")) == [
        "Patient", "ServiceRequest"]

    world.up["openmrs_read"] = True
    hub.poll()
    assert sorted(world.writes) == ALL_WRITES


def test_modules_that_are_not_deployed_are_not_failures(world, start, monkeypatch):
    monkeypatch.setenv("OPENHIS_PROFILES", "emr,imaging")
    world.up.update(openelis=False, odoo=False)
    hub = start()
    hub.poll()
    assert hub.rows() == []
    assert hub.topics() == ["patient.registered", "patient.corrected"]
    hub.poll()
    assert hub.topics() == ["patient.registered", "patient.corrected"]

    monkeypatch.setenv("OPENHIS_PROFILES", "emr,imaging,laboratory,erp")
    world.up.update(openelis=True, odoo=True)
    start().poll()
    assert sorted(world.writes) == ALL_WRITES


def test_items_marked_by_the_previous_version_are_not_sent_again(world, start):
    hub = start()

    async def upgrade():
        r = hub.worker._redis
        await r.sadd("hub:dedup:patients", "PAT-1")
        await r.sadd("hub:dedup:orders", "ORDER-1")
        await r.sadd("hub:dedup:results", "obs-1/1")
        await hub.worker.poll_once()
        return await r.ttl("hub:dedup:results")
    assert hub.run(upgrade) > 6 * 24 * 3600, "an item still listed upstream must not expire"
    assert world.writes == ["odoo:res.partner"]


# ── webhooks ────────────────────────────────────────────────────────────────

ORTHANC = "http://orthanc:8042"


@pytest.fixture
def orthanc(keycloak):
    keycloak.get(path__regex=r"^/instances/").mock(
        return_value=httpx.Response(200, json={"ParentSeries": "ser-1"}))
    keycloak.get(f"{ORTHANC}/series/ser-1").mock(return_value=httpx.Response(200, json={
        "ParentStudy": "stu-1", "Instances": ["i-1", "i-2"],
        "MainDicomTags": {"Modality": "CR", "SeriesInstanceUID": "1.2.3"}}))
    keycloak.get(f"{ORTHANC}/studies/stu-1").mock(return_value=httpx.Response(200, json={
        "PatientMainDicomTags": {"PatientID": "MRN-1"},
        "MainDicomTags": {"StudyInstanceUID": "1.2"}}))
    return keycloak


def test_imaging_study_is_retried_until_openmrs_takes_it(world, start, orthanc):
    hub = start()
    world.up["openmrs_write"] = False
    for instance in ("i-1", "i-2"):
        hub.run(hub.events._handle_dicom_stored, {"instanceId": instance})
    assert hub.rows(event_type="fhir_pushed") == []
    # Two images of one series are one ImagingStudy: one entry to retry.
    assert len(hub.rows(event_type="fhir_push_failed", resource_type="ImagingStudy")) == 1
    # The study is in Orthanc whatever OpenMRS thinks of it.
    assert hub.topics() == ["dicom.stored", "dicom.stored"]

    world.up["openmrs_write"] = True
    world.now += 20
    hub.poll()
    assert world.writes.count("openmrs:ImagingStudy") == 1
    assert hub.topics().count("dicom.stored") == 2


def test_imaging_study_accepted_at_once(world, start, orthanc):
    """The rows V&V S3.5 looks for."""
    hub = start()
    hub.run(hub.events._handle_dicom_stored, {"instanceId": "i-1"})
    assert hub.rows(event_type="webhook_received", direction="orthanc→hub",
                    resource_type="ImagingStudy")
    assert hub.rows(event_type="fhir_pushed", direction="hub→omrs",
                    resource_type="ImagingStudy", status="ok")


def test_an_openmrs_without_imaging_study_is_not_asked_again(world, start, orthanc):
    """What the OpenMRS image of the emr profile answers."""
    hub = start()
    world.up["openmrs_write"], world.status = False, 404
    world.body = {"resourceType": "OperationOutcome", "issue": [
        {"diagnostics": "HAPI-0302: Unknown resource type 'ImagingStudy'"}]}
    hub.run(hub.events._handle_dicom_stored, {"instanceId": "i-1"})
    (row,) = hub.rows(resource_type="ImagingStudy", direction="hub→omrs")
    assert (row["event_type"], row["status"]) == ("fhir_push_failed", "not_supported")
    world.now += 3600
    hub.run(hub.worker.delivery.drain)
    assert len(hub.rows(resource_type="ImagingStudy", direction="hub→omrs")) == 1
    assert hub.topics() == ["dicom.stored"]


def test_any_other_404_for_an_imaging_study_is_retried(world, start, orthanc):
    hub = start()
    world.up["openmrs_write"], world.status = False, 404
    hub.run(hub.events._handle_dicom_stored, {"instanceId": "i-1"})
    world.up["openmrs_write"] = True
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    assert world.writes.count("openmrs:ImagingStudy") == 1


def test_orthanc_unavailable_is_retried(world, start, keycloak):
    down = keycloak.get(path__regex=r"^/instances/").mock(return_value=httpx.Response(503))
    hub = start()
    hub.run(hub.events._handle_dicom_stored, {"instanceId": "i-1"})
    assert [e["status"] for e in hub.rows(event_type="dicom_fetch_failed")] == ["failed"]
    assert hub.topics() == []
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    assert down.call_count == 2


def _ai_job(keycloak, response):
    return keycloak.get("http://ai-controller:8000/api/jobs/job-12345").mock(return_value=response)


def test_ai_job_that_cannot_be_read_is_not_reported_as_pushed(world, start, keycloak):
    _ai_job(keycloak, httpx.Response(403, json={"detail": "forbidden"}))
    hub = start()
    hub.run(hub.events._handle_ai_job, {"job_id": "job-12345"})
    assert hub.rows(event_type="fhir_pushed") == []
    assert [e["status"] for e in hub.rows(event_type="ai_fetch_failed")] == ["failed"]


@pytest.mark.parametrize("path,payload", [
    ("report-final", {"report_id": 7, "order_id": 42}),
    ("dicom-stored", {"instanceId": "i-1"}),
    ("ai-job-completed", {"job_id": "job-12345"}),
])
def test_an_acknowledged_event_is_already_stored(world, start, path, payload):
    """Senders stop at the first 2xx, so it must not depend on what follows:
    here the hub dies right after answering."""
    from fastapi.testclient import TestClient
    hub = start()

    async def killed(*_args, **_kwargs):
        return None
    for name in ("_handle_report_final", "_handle_dicom_stored", "_handle_ai_job"):
        setattr(hub.events, name, killed)
    # No `with`: the lifespan would start the background loops.
    answer = TestClient(hub.main.app).post(f"/api/events/{path}", json=payload)
    assert answer.status_code == 200

    restarted = start()
    tried = []

    async def send(p):
        tried.append(p)
        return "done"
    kind = path.removesuffix("-completed")
    routes = restarted.worker.delivery.ROUTES
    routes[kind] = type(routes[kind])("X", "x→y", "sent", "not_sent", send)
    world.now += 200
    restarted.run(restarted.worker.delivery.drain)
    restarted.run(restarted.worker.delivery.drain)
    assert tried == [payload]


def test_event_that_cannot_be_stored_is_not_acknowledged(world, start, monkeypatch):
    from fastapi.testclient import TestClient
    hub = start()
    monkeypatch.setattr(hub.worker.retry_queue, "AUDIT_DB_PATH", "/nonexistent/hub.db")
    app = TestClient(hub.main.app, raise_server_exceptions=False)
    r = app.post("/api/events/report-final", json={"report_id": 7, "order_id": 42})
    assert r.status_code == 500


def test_an_older_delivery_does_not_erase_a_newer_event(world, start):
    hub = start()
    queue, delivery = hub.worker.retry_queue, hub.worker.delivery

    async def scenario():
        async def send(_payload):
            await delivery.accept("k", "1", {"v": 2})   # arrives meanwhile
            return "done"
        delivery.ROUTES["k"] = delivery.Route("X", "x→y", "sent", "not_sent", send)
        entry = await delivery.accept("k", "1", {"v": 1})
        await delivery.deliver("k", "1", {"v": 1}, entry=entry)
        return [(await queue.get(entry))[2] for entry in await queue.due(world.now + 200)]
    assert hub.run(scenario) == [{"v": 2}]


def test_audit_detail_does_not_leak_the_query_string(world, start, orthanc):
    """The patient lookup carries the MRN in its URL."""
    hub = start()
    world.up["openmrs_read"] = False
    hub.run(hub.events._handle_dicom_stored, {"instanceId": "i-1"})
    (row,) = hub.rows(event_type="fhir_push_failed")
    assert "HTTP 503" in row["detail"]
    assert "MRN-1" not in row["detail"]


def test_an_item_of_a_newer_version_does_not_stop_the_others(world, start):
    """A site that goes back to this version may have some in its queue."""
    hub = start()
    queue, delivery = hub.worker.retry_queue, hub.worker.delivery
    sent = []

    async def scenario():
        async def send(payload):
            sent.append(payload)
            return "done"
        delivery.ROUTES["k"] = delivery.Route("X", "x→y", "sent", "not_sent", send)
        await queue.put("of-a-newer-version", "1", {"v": 1}, 3, world.now - 20)
        await queue.put("k", "2", {"v": 2}, 1, world.now - 10)
        await delivery.drain()
        return await queue.due(world.now + 60), await queue.depth()
    assert hub.run(scenario) == ([], 1)         # kept for the next upgrade
    assert sent == [{"v": 2}]
