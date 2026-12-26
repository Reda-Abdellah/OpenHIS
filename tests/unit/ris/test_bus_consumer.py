"""DEF-051: the imaging orders of OpenMRS enter the worklist through the bus.

Events go through a real stream (fakeredis) and the BusConsumer of the SDK, and
are read back through the API.
"""
import asyncio
import json
import sqlite3

import fakeredis.aioredis
import pytest

ORDER = {
    "omrs_id": "0b0a1f6e-1111-4222-8333-444455556666", "mrn": "HOSP-7",
    "patient_name": "Awa Diallo", "birth_date": "1985-05-05", "sex": "F",
    "exam": "X-ray, hip - LEFT", "priority": "STAT", "scheduled_date": None,
    "requesting_physician": "Dr Grey", "clinical_info": "fall",
}


@pytest.fixture
def bus(client, monkeypatch):
    """Function that delivers events to the RIS; returns what is left pending."""
    import bus_consumer
    import openhis_sdk.bus as sdk
    server = fakeredis.FakeServer()

    def deliver(*events):
        async def scenario():
            r = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
            monkeypatch.setattr(sdk.aioredis, "from_url", lambda *_a, **_k: r)
            # As the hub does: an event published before the RIS starts is kept.
            try:
                await r.xgroup_create(sdk.STREAM, "ris", id="0", mkstream=True)
            except sdk.aioredis.ResponseError:
                pass
            for event_type, payload in events:
                await r.xadd(sdk.STREAM, {"type": event_type, "payload": json.dumps(payload)})
            task = asyncio.create_task(bus_consumer.consume_loop())
            await asyncio.sleep(0.2)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return (await r.xpending(sdk.STREAM, "ris"))["pending"]
        return asyncio.run(scenario())
    return deliver


def test_an_openmrs_order_enters_the_worklist(client, bus):
    assert bus(("imaging_order.routed", ORDER)) == 0
    (row,) = client.get("/api/worklist").json()
    assert {k: row[k] for k in (
        "openmrs_order_id", "mrn", "patient_name", "birth_date", "sex", "exam", "priority",
        "status", "requesting_physician", "clinical_info")} == {
        "openmrs_order_id": ORDER["omrs_id"], "mrn": "HOSP-7", "patient_name": "Awa Diallo",
        "birth_date": "1985-05-05", "sex": "F", "exam": "X-ray, hip - LEFT",
        "priority": "STAT", "status": "PENDING", "requesting_physician": "Dr Grey",
        "clinical_info": "fall"}
    # OpenMRS has none of these. Left empty rather than guessed.
    assert (row["modality"], row["body_part"], row["accession_number"]) == ("", None, None)


def test_an_event_delivered_twice_makes_one_order(client, bus):
    bus(("imaging_order.routed", ORDER))
    (row,) = client.get("/api/worklist").json()
    client.patch(f"/api/orders/{row['id']}", json={"status": "COMPLETED", "modality": "CR"})
    bus(("imaging_order.routed", ORDER))
    (after,) = client.get("/api/worklist").json()
    assert (after["status"], after["modality"]) == ("COMPLETED", "CR"), "work done is kept"


def test_orders_of_one_patient_share_the_patient(client, bus, patient):
    bus(("imaging_order.routed", {**ORDER, "mrn": patient["mrn"]}),
        ("imaging_order.routed", {**ORDER, "mrn": patient["mrn"], "omrs_id": "another"}))
    assert len(client.get("/api/worklist").json()) == 2
    assert [p["patient_name"] for p in client.get("/api/patients").json()] == ["Test Patient"]


def test_other_events_are_ignored(client, bus):
    assert bus(("patient.synced", {"mrn": "HOSP-7"})) == 0
    assert client.get("/api/worklist").json() == []


def test_an_unusable_event_is_kept_for_the_dead_letter_queue(client, bus):
    assert bus(("imaging_order.routed", {"omrs_id": "x"}), ("imaging_order.routed", ORDER)) == 1
    assert len(client.get("/api/worklist").json()) == 1
    assert len(client.get("/api/patients").json()) == 1


def test_a_database_of_the_previous_version_is_upgraded(client, bus, order):
    import database
    db = sqlite3.connect(database.DB_PATH)
    db.executescript("""DROP INDEX idx_orders_openmrs;
                        ALTER TABLE orders DROP COLUMN openmrs_order_id;
                        ALTER TABLE orders DROP COLUMN exam;""")
    db.close()
    database.init_db()
    database.init_db()
    bus(("imaging_order.routed", ORDER), ("imaging_order.routed", ORDER))
    assert {(o["exam"], o["modality"]) for o in client.get("/api/orders").json()} == {
        (None, "CT"), ("X-ray, hip - LEFT", "")}
