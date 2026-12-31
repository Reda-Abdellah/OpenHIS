"""Unit tests — hub patient.synced consumer (DEF-010 closure).

Dispatch-level tests with the MPI reads and the OpenELIS adapter
monkeypatched; no Redis, no network.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import fakeredis.aioredis
import pytest

HUB_PATH = str(
    Path(__file__).parent.parent.parent.parent / "services" / "integration-hub"
)


def _clear_hub_modules() -> None:
    for mod in list(sys.modules.keys()):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_DB_PATH", str(tmp_path / "hub-audit.db"))
    monkeypatch.setenv("ROOT_PATH", "")
    monkeypatch.setenv("OPENMRS_URL", "http://openmrs-test:9996")
    monkeypatch.setenv("OPENELIS_URL", "http://openelis-test:9996")
    monkeypatch.setenv("ODOO_URL", "http://odoo-test:9996")
    monkeypatch.setenv("ODOO_DB", "odoo")
    monkeypatch.delenv("REDIS_URL", raising=False)

    if HUB_PATH not in sys.path:
        sys.path.insert(0, HUB_PATH)
    _clear_hub_modules()

    import app.bus_consumer as bc
    yield bc
    _clear_hub_modules()


MASTER = {
    "id": "m-1", "mrn": "MRN-42", "firstname": "Awa", "lastname": "Diallo",
    "sex": "female", "birthdate": "1990-02-01", "status": "active",
}
XREFS = [{"system": "openmrs", "system_id": "omrs-abc"}]


def _silence_audit(monkeypatch, bc):
    calls: list[tuple] = []

    async def rec(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(bc.delivery.audit, "log_event", rec)
    return calls


def test_non_mpi_events_are_ignored(consumer, monkeypatch):
    called = []

    async def boom(path):
        called.append(path)

    monkeypatch.setattr(consumer, "_mpi_get", boom)
    asyncio.run(consumer._handle_patient_synced(
        {"omrs_id": "x", "oe_id": "y", "source": "integration-hub"}))
    asyncio.run(consumer._handle_patient_synced({"mrn": "M1"}))  # no source
    assert called == []


def test_mpi_event_upserts_into_openelis(consumer, monkeypatch):
    audits = _silence_audit(monkeypatch, consumer)
    upserted: list[dict] = []

    async def fake_mpi_get(path):
        if path == "/api/patients/m-1":
            return dict(MASTER)
        if path.startswith("/api/crossref"):
            return list(XREFS)
        raise AssertionError(f"unexpected MPI path {path}")

    async def fake_upsert(patient):
        upserted.append(patient)
        return "oe-9"

    monkeypatch.setattr(consumer, "_mpi_get", fake_mpi_get)
    monkeypatch.setattr(consumer.openelis, "upsert_patient", fake_upsert)

    asyncio.run(consumer._handle_patient_synced(
        {"master_id": "m-1", "mrn": "MRN-42", "source": "mpi"}))

    assert len(upserted) == 1
    patient = upserted[0]
    assert patient["resourceType"] == "Patient"
    idents = {(i.get("system"), i["value"]) for i in patient["identifier"]}
    assert (consumer.MRN_SYSTEM, "MRN-42") in idents
    assert ("urn:openhis:openmrs", "omrs-abc") in idents
    assert patient["gender"] == "female"
    assert patient["birthDate"] == "1990-02-01"
    assert any(a[0] == "patient_synced" and a[3] == "mpi→oe" for a in audits)


@pytest.mark.parametrize("master, xrefs, corrected", [
    ({}, [], ["oe-9"]),                         # changed in the MPI, its only origin
    ({}, XREFS, []),                            # the worker does it, from OpenMRS
    ({"status": "merged"}, [], []),
])
def test_already_mapped_master_is_corrected_not_duplicated(
        consumer, monkeypatch, master, xrefs, corrected):
    """OE re-keys identifiers, so a re-emitted event must not re-create."""
    audits = _silence_audit(monkeypatch, consumer)
    upserts, corrections = [], []

    async def fake_mapped(master_id):
        return "oe-9"

    async def fake_mpi_get(path):
        return {**MASTER, **master} if "patients" in path else xrefs

    async def fake_correct(oe_id, patient):
        assert patient["birthDate"] == "1990-02-01"
        corrections.append(oe_id)
        return True

    async def fake_upsert(patient):
        upserts.append(patient)
        return "oe-dup"

    monkeypatch.setattr(consumer, "_get_mapped_oe_id", fake_mapped)
    monkeypatch.setattr(consumer, "_mpi_get", fake_mpi_get)
    monkeypatch.setattr(consumer.openelis, "correct_patient", fake_correct)
    monkeypatch.setattr(consumer.openelis, "upsert_patient", fake_upsert)

    asyncio.run(consumer._handle_patient_synced(
        {"master_id": "m-1", "mrn": "MRN-42", "source": "mpi"}))

    assert upserts == [], "a mapped master_id must never be re-upserted"
    assert corrections == corrected
    assert [a[4] for a in audits] == ["ok"]


def test_the_patients_sent_before_are_checked_once(consumer, monkeypatch):
    """DEF-114: OpenELIS has their birth dates with the day and the month exchanged."""
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    checked = []

    async def fake_deliver(kind, master_id, payload):
        assert (kind, payload) == (consumer.KIND, {"master_id": master_id})
        checked.append(master_id)

    monkeypatch.setattr(consumer, "_get_map_client", lambda: redis)
    monkeypatch.setattr(consumer.delivery, "deliver", fake_deliver)

    async def scenario():
        await redis.hset(consumer._MAP_KEY, mapping={"m-1": "oe-1", "m-2": "oe-2"})
        await consumer.check_known_patients()
        await redis.hset(consumer._MAP_KEY, "m-3", "oe-3")
        await consumer.check_known_patients()

    asyncio.run(scenario())
    assert sorted(checked) == ["m-1", "m-2", "m-3"]


@pytest.mark.parametrize("down", ["patients", "crossref", "openelis"])
def test_a_patient_waits_for_an_application_that_is_down(consumer, monkeypatch, down):
    """DEF-093: the bus gave up after 5 deliveries, less than 3 minutes. Nobody
    sent the patient again, OpenELIS never knew them."""
    audits = _silence_audit(monkeypatch, consumer)
    broken = {down}
    sent = []

    async def fake_mpi_get(path):
        if any(name in path for name in broken):
            return None
        return dict(MASTER) if "patients" in path else list(XREFS)

    async def fake_upsert(patient):
        if "openelis" in broken:
            raise ConnectionError("OpenELIS down")
        sent.append(patient)
        return "oe-9"

    clock = [1000.0]
    monkeypatch.setattr(consumer.delivery.time, "time", lambda: clock[0])
    monkeypatch.setattr(consumer, "_mpi_get", fake_mpi_get)
    monkeypatch.setattr(consumer.openelis, "upsert_patient", fake_upsert)

    async def scenario():
        # The event is taken: the queue of the hub owes the patient from now on.
        await consumer._handle_patient_synced({"master_id": "m-1", "source": "mpi"})
        for _ in range(20):
            clock[0] += 3600
            await consumer.delivery.drain()
        assert sent == []
        broken.clear()
        clock[0] += 3600
        await consumer.delivery.drain()
        await consumer.delivery.drain()

    asyncio.run(scenario())
    assert len(sent) == 1
    assert ("urn:openhis:openmrs", "omrs-abc") in {
        (i.get("system"), i["value"]) for i in sent[0]["identifier"]}
    assert [a[0] for a in audits][0] == "patient_sync_failed"
    assert [a[0] for a in audits][-1] == "retry_ok"
