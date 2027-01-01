"""
bus_consumer — MPI subscriber for the openhis:events Redis stream.

Listens for patient.registered events published by the integration-hub,
upserts the master patient record, registers OpenMRS and OpenELIS crossrefs,
then publishes patient.synced so downstream consumers (analytics, hl7) have
a stable master_id to reference. patient.corrected changes the name, the birth
date or the sex of a patient who is already there. patient.merge_seen puts two
records in the review queue: OpenMRS merged these patients.

Consumer group: mpi
Consumer name:  mpi-1
"""
import datetime
import logging
import os

import redis.asyncio as aioredis

from database import get_db, row_to_dict, new_id
from openhis_sdk.bus import BusConsumer, publish_event
from routers.matching import propose_merge
from routers.patients import surviving_record

log = logging.getLogger("mpi.bus")

REDIS_URL: str = os.environ.get("REDIS_URL", "")

_redis_client: aioredis.Redis | None = None


def _get_redis() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis_client


async def _handle_patient_registered(payload: dict) -> None:
    """
    Upsert master patient from a patient.registered event, register crossrefs
    for every known system ID, then publish patient.synced with the master_id.
    An event for the MRN of a merged record applies to the surviving record.

    Expected payload keys:
        mrn, omrs_id, oe_id (optional), firstname, lastname, birthdate, sex
    """
    mrn     = (payload.get("mrn") or "").strip()
    omrs_id = payload.get("omrs_id")
    oe_id   = payload.get("oe_id")

    if not mrn:
        log.debug("patient.registered skipped — no MRN in payload")
        return

    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    with get_db() as db:
        # ── 1. Look up existing master by MRN ────────────────────────────────
        master = surviving_record(db, mrn)

        if master:
            # Non-destructive demographic update: fill gaps only
            fields = {
                "firstname": payload.get("firstname"),
                "lastname":  payload.get("lastname"),
                "birthdate": payload.get("birthdate"),
                "sex":       payload.get("sex"),
            }
            updates = {k: v for k, v in fields.items() if v and not master.get(k)}
            if updates:
                updates["updatedat"] = now
                sets = ", ".join(f"{k}=?" for k in updates)
                db.execute(
                    f"UPDATE master_patients SET {sets} WHERE id=?",
                    (*updates.values(), master["id"])
                )
        else:
            # ── 2. Create new master record ───────────────────────────────────
            pid = new_id()
            db.execute(
                "INSERT INTO master_patients"
                "(id,mrn,firstname,lastname,birthdate,sex,createdat,updatedat) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (pid, mrn,
                 payload.get("firstname") or "",
                 payload.get("lastname") or "",
                 payload.get("birthdate"),
                 payload.get("sex"),
                 now, now)
            )
            db.execute(
                "INSERT INTO audit_log(master_id,action,details) VALUES(?,?,?)",
                (pid, "created-from-bus", f"MRN={mrn} omrs_id={omrs_id}")
            )
            master = row_to_dict(
                db.execute("SELECT * FROM master_patients WHERE id=?", (pid,)).fetchone()
            )

        master_id = master["id"]

        # ── 3. Upsert crossrefs for every known system ID ────────────────────
        for system, system_id in [("openmrs", omrs_id), ("openelis", oe_id)]:
            if not system_id:
                continue
            db.execute(
                "INSERT INTO cross_references (master_id, system, system_id, mrn)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(system, system_id) DO UPDATE SET mrn = excluded.mrn",
                (master_id, system, system_id, mrn),
            )

    log.info(
        "MPI upsert complete — MRN=%s master_id=%s omrs=%s oe=%s",
        mrn, master_id, omrs_id, oe_id,
    )

    # ── 4. Publish patient.synced — MPI is the canonical producer of this event
    await publish_event(_get_redis(), "patient.synced", {
        "master_id": master_id,
        "mrn":       master["mrn"],  # the survivor's, if `mrn` was merged
        "omrs_id":   omrs_id,
        "oe_id":     oe_id,
    })


async def _handle_patient_corrected(payload: dict) -> None:
    """Someone corrected this patient in OpenMRS: here too, but for what it does not
    know, such as the day of birth when it only has the year.

    The record of a merged patient is left alone, and the one that replaced it: it
    has its own patient in OpenMRS. So is a record that two patients of OpenMRS share
    because one got the hospital number of the other.
    """
    mrn = (payload.get("mrn") or "").strip()
    new = {f: payload.get(f) or "" for f in ("firstname", "lastname", "birthdate", "sex")}
    with get_db() as db:
        xref = db.execute("SELECT master_id FROM cross_references WHERE system='openmrs'"
                          " AND system_id=?", (payload["omrs_id"],)).fetchone()
        master = row_to_dict(db.execute(
            f"SELECT * FROM master_patients WHERE {'id' if xref else 'mrn'}=? FOR UPDATE",
            (xref["master_id"] if xref else mrn,)).fetchone())
        if not master:
            if not mrn:
                return
            # patient.registered failed, maybe: both come back later
            raise LookupError(f"MRN {mrn} is not in the MPI yet")
        others = db.execute(
            "SELECT EXISTS (SELECT 1 FROM master_patients o WHERE o.mrn = cr.mrn"
            " AND o.merged_into IS NOT NULL) AS merged FROM cross_references cr"
            " WHERE master_id=? AND system='openmrs' AND system_id<>?",
            (master["id"], payload["omrs_id"])).fetchall()
        if others and (master["mrn"] != mrn or not all(o["merged"] for o in others)):
            log.warning("MPI record %s is linked to several patients of OpenMRS: not corrected",
                        master["id"])
            return
        changes = {f: v for f, v in new.items() if v and v not in ("unknown", master[f])
                   and not (f == "birthdate" and (master[f] or "").startswith(v))}
        if master["status"] != "active" or (master["corrected_at"] or 0) > payload["at"]:
            return
        db.execute("UPDATE master_patients SET corrected_at=? WHERE id=?",
                   (payload["at"], master["id"]))
        if not changes:
            return
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        sets = ", ".join(f"{f}=?" for f in changes)
        db.execute(f"UPDATE master_patients SET {sets}, updatedat=? WHERE id=?",
                   (*changes.values(), now, master["id"]))
        db.execute("INSERT INTO audit_log(master_id,action,details) VALUES(?,?,?)",
                   (master["id"], "corrected-from-bus", ", ".join(changes)))
    log.info("MPI record %s corrected: %s", master["id"], ", ".join(changes))


async def _handle_merge_seen(payload: dict) -> None:
    """Someone merged two patients in OpenMRS. Here, a person decides too."""
    with get_db() as db:
        def record(omrs_id: str) -> dict:
            xref = db.execute("SELECT m.mrn FROM master_patients m JOIN cross_references x"
                              " ON x.master_id=m.id WHERE x.system='openmrs' AND system_id=?",
                              (omrs_id,)).fetchone()
            if not xref:    # patient.registered failed, maybe: both come back later
                raise LookupError(f"the OpenMRS patient {omrs_id} is not in the MPI yet")
            return surviving_record(db, xref["mrn"])
        survivor, retired = record(payload["surviving_omrs_id"]), record(payload["retired_omrs_id"])
        if survivor["id"] != retired["id"]:
            propose_merge(db, survivor, retired, "OpenMRS", "integration-hub")


async def consume_loop() -> None:
    """Main consumer loop — runs until the task is cancelled."""
    consumer = BusConsumer(
        redis_url=REDIS_URL,
        group="mpi",
        consumer="mpi-1",
        handlers={"patient.registered": _handle_patient_registered,
                  "patient.corrected": _handle_patient_corrected,
                  "patient.merge_seen": _handle_merge_seen},
    )
    await consumer.run()
