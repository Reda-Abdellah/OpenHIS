"""
Tests for services/mpi/bus_consumer.py.

Bus topology under test (from openhis.service.json + bus_consumer.py):

    integration-hub  ──patient.registered──>  MPI bus_consumer
                                                │
                            upsert master_patients
                            upsert cross_references (openmrs, openelis)
                            insert audit_log row
                                                │
                                                ▼
                                       publish patient.synced

All tests run with REDIS_URL='' (set in conftest) so no real Redis connection is
attempted; publish_event is patched on a per-test basis. The client passed to it
is stubbed for the whole module: redis-py rejects an empty URL.
"""
import asyncio
import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def stub_redis_client(fresh_db, monkeypatch):
    """_get_redis() is evaluated before the patched publish_event is called."""
    import bus_consumer
    monkeypatch.setattr(bus_consumer, "_get_redis", lambda: None)


# ── helpers ────────────────────────────────────────────────────────────────────

def _seed_master_patient(mrn: str, **fields) -> str:
    from database import get_db
    pid = str(uuid.uuid4())
    cols = {"id": pid, "mrn": mrn, "firstname": "Test", "lastname": "Patient",
            "status": "active"}
    cols.update(fields)
    placeholders = ",".join(["?"] * len(cols))
    columns = ",".join(cols.keys())
    with get_db() as db:
        db.execute(
            f"INSERT INTO master_patients ({columns}) VALUES ({placeholders})",
            tuple(cols.values()),
        )
    return pid


# ── _handle_patient_registered ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_mrn_skips_silently():
    import bus_consumer
    from database import get_db
    with patch("bus_consumer.publish_event", new=AsyncMock()) as mock_pub:
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-1", "oe_id": "oe-1"}
        )
    with get_db() as db:
        n_xref = db.execute("SELECT COUNT(*) AS n FROM cross_references").fetchone()["n"]
        n_mp = db.execute("SELECT COUNT(*) AS n FROM master_patients").fetchone()["n"]
    assert n_xref == 0
    assert n_mp == 0
    mock_pub.assert_not_awaited()


@pytest.mark.asyncio
async def test_blank_mrn_skips_silently():
    import bus_consumer
    from database import get_db
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered({"mrn": "   "})
    with get_db() as db:
        n_mp = db.execute("SELECT COUNT(*) AS n FROM master_patients").fetchone()["n"]
    assert n_mp == 0


@pytest.mark.asyncio
async def test_unknown_mrn_creates_master_record():
    """
    Per current contract, an event for an unknown MRN creates a new master
    patient (does not silently drop). The original test asserted the opposite,
    but it referenced a `_handle_patient_synced` function that no longer exists;
    the live `_handle_patient_registered` is canonical and creates on miss.
    """
    import bus_consumer
    from database import get_db
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered({
            "mrn": "NEW-MRN-001", "omrs_id": "omrs-x",
            "firstname": "Alice", "lastname": "Smith",
        })
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM master_patients WHERE mrn=?", ("NEW-MRN-001",)
        ).fetchone()
    assert row is not None
    assert row["firstname"] == "Alice"
    assert row["lastname"] == "Smith"


@pytest.mark.asyncio
async def test_inserts_openmrs_crossref_for_existing_master():
    import bus_consumer
    from database import get_db
    _seed_master_patient("MRN001")
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-uuid-001", "mrn": "MRN001"}
        )
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM cross_references "
            "WHERE system='openmrs' AND system_id='omrs-uuid-001'"
        ).fetchone()
    assert row is not None
    assert row["mrn"] == "MRN001"


@pytest.mark.asyncio
async def test_inserts_both_crossrefs_when_both_ids_present():
    import bus_consumer
    from database import get_db
    _seed_master_patient("MRN002")
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-002", "oe_id": "oe-002", "mrn": "MRN002"}
        )
    with get_db() as db:
        rows = db.execute(
            "SELECT system FROM cross_references WHERE mrn=?", ("MRN002",)
        ).fetchall()
    systems = {r["system"] for r in rows}
    assert systems == {"openmrs", "openelis"}


@pytest.mark.asyncio
async def test_only_openmrs_xref_when_no_oe_id():
    import bus_consumer
    from database import get_db
    _seed_master_patient("MRN004")
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-004", "mrn": "MRN004"}
        )
    with get_db() as db:
        rows = db.execute(
            "SELECT system FROM cross_references WHERE mrn=?", ("MRN004",)
        ).fetchall()
    assert [r["system"] for r in rows] == ["openmrs"]


@pytest.mark.asyncio
async def test_idempotent_on_repeat_call():
    """Replaying the same event must not duplicate cross-references."""
    import bus_consumer
    from database import get_db
    _seed_master_patient("MRN003")
    payload = {"omrs_id": "omrs-003", "oe_id": "oe-003", "mrn": "MRN003"}
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered(payload)
        await bus_consumer._handle_patient_registered(payload)
    with get_db() as db:
        n = db.execute(
            "SELECT COUNT(*) AS n FROM cross_references WHERE mrn=?", ("MRN003",)
        ).fetchone()["n"]
    assert n == 2  # one openmrs + one openelis, no duplicates


@pytest.mark.asyncio
async def test_replay_with_changed_mrn_updates_xref_mrn():
    """
    The ON CONFLICT clause re-asserts the latest MRN on the cross-reference
    row, so a replay with a corrected MRN should update — not duplicate.
    """
    import bus_consumer
    from database import get_db
    _seed_master_patient("MRN-OLD")
    _seed_master_patient("MRN-NEW")
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-rekey", "mrn": "MRN-OLD"}
        )
        await bus_consumer._handle_patient_registered(
            {"omrs_id": "omrs-rekey", "mrn": "MRN-NEW"}
        )
    with get_db() as db:
        rows = db.execute(
            "SELECT mrn FROM cross_references WHERE system_id='omrs-rekey'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["mrn"] == "MRN-NEW"


@pytest.mark.asyncio
async def test_demographic_gap_filling_only_overwrites_blanks():
    """
    Per bus_consumer contract, demographic updates from the bus are
    non-destructive — only fill empty fields, never overwrite a populated one.
    """
    import bus_consumer
    from database import get_db
    pid = _seed_master_patient(
        "MRN-DEMO", firstname="Existing", lastname="", birthdate=None, sex=None
    )
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered({
            "mrn": "MRN-DEMO",
            "firstname": "SHOULD-NOT-OVERWRITE",
            "lastname":  "Filled",
            "birthdate": "1980-01-01",
            "sex":       "M",
        })
    with get_db() as db:
        row = db.execute(
            "SELECT firstname, lastname, birthdate, sex FROM master_patients WHERE id=?",
            (pid,),
        ).fetchone()
    assert row["firstname"] == "Existing"        # preserved
    assert row["lastname"] == "Filled"           # filled (was blank)
    assert row["birthdate"] == "1980-01-01"      # filled
    assert row["sex"] == "M"                     # filled


@pytest.mark.asyncio
async def test_publishes_patient_synced_after_upsert():
    """The handler is the canonical producer of patient.synced."""
    import bus_consumer
    _seed_master_patient("MRN-SYNC")
    mock_pub = AsyncMock()
    with patch("bus_consumer.publish_event", new=mock_pub):
        await bus_consumer._handle_patient_registered({
            "mrn": "MRN-SYNC", "omrs_id": "omrs-sync", "oe_id": "oe-sync",
        })
    mock_pub.assert_awaited_once()
    args, _ = mock_pub.call_args
    # publish_event(client, event_type, payload)
    assert args[1] == "patient.synced"
    payload = args[2]
    assert payload["mrn"] == "MRN-SYNC"
    assert payload["omrs_id"] == "omrs-sync"
    assert payload["oe_id"] == "oe-sync"
    assert payload["master_id"]  # populated UUID, not empty


@pytest.mark.asyncio
async def test_audit_row_recorded_for_new_master():
    import bus_consumer
    from database import get_db
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        await bus_consumer._handle_patient_registered({
            "mrn": "MRN-AUD", "omrs_id": "omrs-aud",
            "firstname": "A", "lastname": "B",
        })
    with get_db() as db:
        rows = db.execute(
            "SELECT action, details FROM audit_log "
            "WHERE master_id=(SELECT id FROM master_patients WHERE mrn=?)",
            ("MRN-AUD",),
        ).fetchall()
    actions = [r["action"] for r in rows]
    assert "created-from-bus" in actions


# ── DEF-025: events for a merged (retired) record ─────────────────────────────


def _rows(sql, params=()):
    from database import get_db
    with get_db() as db:
        return [dict(r) for r in db.execute(sql, params).fetchall()]


def _retire(pid, into):
    from database import get_db
    with get_db() as db:
        db.execute("UPDATE master_patients SET status='merged', merged_into=? WHERE id=?",
                   (into, pid))


async def _deliver(**payload):
    """Handle one patient.registered event; return the patient.synced payload."""
    import bus_consumer
    with patch("bus_consumer.publish_event", new=AsyncMock()) as pub:
        await bus_consumer._handle_patient_registered(payload)
    (_, event_type, synced), _ = pub.await_args
    assert event_type == "patient.synced"
    return synced


@pytest.mark.asyncio
async def test_event_for_a_merged_mrn_goes_to_the_survivor(client):
    kept = _seed_master_patient("KEEP", firstname="Zoe", birthdate=None)
    gone = _seed_master_patient("GONE", firstname="Zoe", phone="keep-me-out")
    r = client.post(f"/api/patients/{kept}/merge", json={"merge_id": gone})
    assert r.status_code == 200
    retired = _rows("SELECT * FROM master_patients WHERE id=?", (gone,))

    synced = await _deliver(mrn="GONE", omrs_id="omrs-new", oe_id="oe-new",
                            firstname="Other", birthdate="1980-01-01")

    assert (synced["master_id"], synced["mrn"]) == (kept, "KEEP")
    assert _rows("SELECT system, master_id FROM cross_references ORDER BY system") == [
        {"system": "openelis", "master_id": kept}, {"system": "openmrs", "master_id": kept}]
    # Same rule as for any event: fill the gaps, never overwrite.
    (survivor,) = _rows("SELECT * FROM master_patients WHERE id=?", (kept,))
    assert (survivor["firstname"], survivor["birthdate"]) == ("Zoe", "1980-01-01")
    assert _rows("SELECT * FROM master_patients WHERE id=?", (gone,)) == retired
    assert len(_rows("SELECT id FROM master_patients")) == 2


@pytest.mark.asyncio
async def test_event_follows_a_chain_of_merges(client):
    a, b, c = (_seed_master_patient(m) for m in ("CH-A", "CH-B", "CH-C"))
    client.post(f"/api/patients/{b}/merge", json={"merge_id": a})
    client.post(f"/api/patients/{c}/merge", json={"merge_id": b})
    synced = await _deliver(mrn="CH-A", omrs_id="omrs-chain")
    assert (synced["master_id"], synced["mrn"]) == (c, "CH-C")
    assert _rows("SELECT master_id FROM cross_references") == [{"master_id": c}]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["loop", "self", "no-target"])
async def test_event_is_refused_when_no_survivor_can_be_found(broken):
    """Fail with a readable reason (the bus parks it) rather than loop or guess."""
    a, b = _seed_master_patient("BR-A"), _seed_master_patient("BR-B")
    _retire(a, {"loop": b, "self": a, "no-target": None}[broken])
    if broken == "loop":
        _retire(b, a)
    with pytest.raises(LookupError, match="BR-A.*no active record"):
        await asyncio.wait_for(_deliver(mrn="BR-A", omrs_id="omrs-br"), timeout=5)
    assert _rows("SELECT * FROM cross_references") == []


# ── consume_loop disabled when REDIS_URL empty ────────────────────────────────


@pytest.mark.asyncio
async def test_consume_loop_returns_immediately_without_redis_url(monkeypatch):
    """
    The SDK BusConsumer.run() returns immediately when redis_url is empty.
    consume_loop() wraps it, so the same guard applies and the task completes
    without raising.
    """
    import bus_consumer
    monkeypatch.setattr(bus_consumer, "REDIS_URL", "")
    # Should complete within a short timeout — no blocking on Redis I/O
    await asyncio.wait_for(bus_consumer.consume_loop(), timeout=2.0)


# ── End-to-end dispatch via SDK BusConsumer._process ──────────────────────────


@pytest.mark.asyncio
async def test_sdk_consumer_dispatches_patient_registered_to_handler():
    """
    Verifies the SDK-level dispatch path (BusConsumer._process) routes a
    patient.registered stream entry to MPI's handler with the deserialised
    payload. This replaces the obsolete _process_message tests.
    """
    import bus_consumer
    from database import get_db
    from openhis_sdk.bus import BusConsumer

    _seed_master_patient("MRN-SDK")
    with patch("bus_consumer.publish_event", new=AsyncMock()):
        consumer = BusConsumer(
            redis_url="",
            group="mpi",
            consumer="mpi-test",
            handlers={"patient.registered": bus_consumer._handle_patient_registered},
        )
        await consumer._process(
            "1-1",
            {
                "type": "patient.registered",
                "payload": json.dumps({"mrn": "MRN-SDK", "omrs_id": "omrs-sdk"}),
            },
        )

    with get_db() as db:
        row = db.execute(
            "SELECT 1 FROM cross_references WHERE system='openmrs' AND system_id='omrs-sdk'"
        ).fetchone()
    assert row is not None


@pytest.mark.asyncio
async def test_sdk_consumer_ignores_unknown_event_types():
    from openhis_sdk.bus import BusConsumer

    handler = AsyncMock()
    consumer = BusConsumer(
        redis_url="",
        group="mpi",
        consumer="mpi-test",
        handlers={"patient.registered": handler},
    )
    await consumer._process(
        "1-1",
        {"type": "lab.result.ready", "payload": json.dumps({"oe_id": "x"})},
    )
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_sdk_consumer_propagates_handler_exceptions():
    """
    A failing handler re-raises out of _process so the consumer loop can
    leave the entry pending instead of acking it (ack-on-success semantics,
    see ADR 0005). The loop-level DLQ behaviour is covered in
    tests/unit/sdk/test_bus.py.
    """
    from openhis_sdk.bus import BusConsumer

    async def raises(_payload):
        raise RuntimeError("boom")

    consumer = BusConsumer(
        redis_url="",
        group="mpi",
        consumer="mpi-test",
        handlers={"patient.registered": raises},
    )
    with pytest.raises(RuntimeError, match="boom"):
        await consumer._process(
            "1-1",
            {"type": "patient.registered", "payload": "{}"},
        )


# ── patient.corrected (DEF-111) ──────────────────────────────────────────────

CORRECTED = {"omrs_id": "omrs-1", "at": 1000.0, "mrn": "MRN-C", "full_name": "Lila Benali", "firstname": "Lila",
             "lastname": "Benali", "birthdate": "1990-01-02", "sex": "female"}


def _record(pid: str) -> tuple:
    from database import get_db
    with get_db() as db:
        r = db.execute("SELECT * FROM master_patients WHERE id=?", (pid,)).fetchone()
        audit = db.execute("SELECT details FROM audit_log WHERE master_id=? AND action=?",
                           (pid, "corrected-from-bus")).fetchall()
    return (r["firstname"], r["lastname"], r["birthdate"], r["sex"]), [a["details"] for a in audit]


@pytest.mark.asyncio
async def test_a_patient_corrected_in_openmrs():
    import bus_consumer
    pid = _seed_master_patient("MRN-C", firstname="Lila", lastname="Unknown",
                               birthdate="1990-02-01", sex="female")
    for _ in range(2):      # the bus may deliver an event twice
        await bus_consumer._handle_patient_corrected(CORRECTED)
    assert _record(pid) == (("Lila", "Benali", "1990-01-02", "female"), ["lastname, birthdate"])


@pytest.mark.asyncio
@pytest.mark.parametrize("less", [
    {"birthdate": "1990", "sex": "unknown"}, {"birthdate": None, "sex": None, "firstname": ""}])
async def test_what_openmrs_does_not_know_erases_nothing(less):
    import bus_consumer
    pid = _seed_master_patient("MRN-C", firstname="Lila", lastname="Benali",
                               birthdate="1990-01-02", sex="female")
    await bus_consumer._handle_patient_corrected({**CORRECTED, **less})
    assert _record(pid) == (("Lila", "Benali", "1990-01-02", "female"), [])


@pytest.mark.asyncio
async def test_a_merged_record_does_not_change_the_one_that_replaced_it():
    import bus_consumer
    survivor = _seed_master_patient("MRN-S", firstname="Leila", lastname="Benali")
    retired = _seed_master_patient("MRN-C", status="merged", merged_into=survivor)
    await bus_consumer._handle_patient_corrected(CORRECTED)
    assert _record(survivor)[0][0] == "Leila" and _record(retired)[1] == []


@pytest.mark.asyncio
async def test_a_correction_before_its_patient_comes_back_later():
    import bus_consumer
    with pytest.raises(LookupError):
        await bus_consumer._handle_patient_corrected(CORRECTED)
    await bus_consumer._handle_patient_corrected({**CORRECTED, "mrn": ""})     # known to nobody


def _link(pid: str, *omrs_ids: str, mrn: str = "MRN-C") -> None:
    from database import get_db
    with get_db() as db:
        for omrs_id in omrs_ids:
            db.execute("INSERT INTO cross_references (master_id, system, system_id, mrn)"
                       " VALUES (?, 'openmrs', ?, ?)", (pid, omrs_id, mrn))


@pytest.mark.asyncio
async def test_a_patient_is_found_by_the_link_before_the_number():
    """The number moved from this patient to another one."""
    import bus_consumer
    mine = _seed_master_patient("MRN-OLD", firstname="Lila", lastname="Unknown")
    other = _seed_master_patient("MRN-C", firstname="Awa", lastname="Diallo")
    _link(mine, "omrs-1")
    _link(other, "omrs-2")
    await bus_consumer._handle_patient_corrected(CORRECTED)
    assert _record(mine)[0][1] == "Benali" and _record(other)[0][:2] == ("Awa", "Diallo")


@pytest.mark.asyncio
@pytest.mark.parametrize("links", [("omrs-2",), ("omrs-1", "omrs-2")])
async def test_a_record_that_two_patients_share_is_not_corrected(links):
    """The second one got the hospital number of the first."""
    import bus_consumer
    pid = _seed_master_patient("MRN-C", firstname="Awa", lastname="Diallo")
    _link(pid, *links)
    await bus_consumer._handle_patient_corrected(CORRECTED)
    assert _record(pid)[0][:2] == ("Awa", "Diallo")


@pytest.mark.asyncio
async def test_the_record_that_replaced_another_follows_its_own_patient():
    import bus_consumer
    pid = _seed_master_patient("MRN-C", firstname="Lila", lastname="Unknown")
    _seed_master_patient("MRN-R", status="merged", merged_into=pid)
    _link(pid, "omrs-1")
    _link(pid, "omrs-retired", mrn="MRN-R")
    await bus_consumer._handle_patient_corrected(
        {**CORRECTED, "omrs_id": "omrs-retired", "mrn": "MRN-R", "lastname": "Other"})
    assert _record(pid)[0][1] == "Unknown"
    await bus_consumer._handle_patient_corrected(CORRECTED)
    assert _record(pid)[0][1] == "Benali"

    _link(pid, "omrs-2")        # had MRN-C too, before or after omrs-1
    await bus_consumer._handle_patient_corrected({**CORRECTED, "lastname": "Third"})
    assert _record(pid)[0][1] == "Benali"


@pytest.mark.asyncio
async def test_an_older_correction_that_comes_back_changes_nothing():
    import bus_consumer
    pid = _seed_master_patient("MRN-C", firstname="Lila", lastname="Benali")
    await bus_consumer._handle_patient_corrected(CORRECTED)     # the same name: its time counts
    await bus_consumer._handle_patient_corrected({**CORRECTED, "at": 990.0, "lastname": "Older"})
    assert _record(pid)[0][1] == "Benali"


# ── _handle_merge_seen (DEF-127) ─────────────────────────────────────────────

MERGE = {"surviving_omrs_id": "omrs-kept", "retired_omrs_id": "omrs-gone"}


def _known_in_openmrs(omrs_id: str, mrn: str) -> str:
    from database import get_db
    pid = _seed_master_patient(mrn)
    with get_db() as db:
        db.execute("INSERT INTO cross_references (master_id,system,system_id,mrn) VALUES (?,'openmrs',?,?)",
                   (pid, omrs_id, mrn))
    return pid


def _candidates() -> list[dict]:
    from database import get_db, rows_to_list
    with get_db() as db:
        return rows_to_list(db.execute("SELECT * FROM match_candidates").fetchall())


@pytest.mark.asyncio
async def test_patients_merged_in_openmrs_wait_for_a_person():
    import bus_consumer
    from database import get_db
    kept, gone = _known_in_openmrs("omrs-kept", "MRN-KEPT"), _known_in_openmrs("omrs-gone", "MRN-GONE")
    await bus_consumer._handle_merge_seen(MERGE)
    await bus_consumer._handle_merge_seen(MERGE)        # the bus may repeat it
    [pair] = _candidates()
    assert {pair["master_id_a"], pair["master_id_b"]} == {kept, gone}
    assert (pair["status"], pair["requested_by"], pair["requested_survivor"]) == ("pending", "OpenMRS", kept)
    with get_db() as db:
        assert db.execute("SELECT status FROM master_patients WHERE id=?", (gone,)).fetchone()["status"] == "active"


@pytest.mark.asyncio
async def test_patients_already_merged_in_the_mpi():
    import bus_consumer
    from database import get_db
    kept, gone = _known_in_openmrs("omrs-kept", "MRN-KEPT"), _known_in_openmrs("omrs-gone", "MRN-GONE")
    with get_db() as db:
        db.execute("UPDATE master_patients SET status='merged', merged_into=? WHERE id=?", (kept, gone))
    await bus_consumer._handle_merge_seen(MERGE)
    assert _candidates() == []


@pytest.mark.asyncio
async def test_a_merge_seen_before_the_patients():
    """The event comes back later."""
    import bus_consumer
    _known_in_openmrs("omrs-kept", "MRN-KEPT")
    with pytest.raises(LookupError):
        await bus_consumer._handle_merge_seen(MERGE)
