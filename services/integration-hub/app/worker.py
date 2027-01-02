"""
Background polling worker.

Runs a continuous loop every POLL_INTERVAL_S seconds:
  1. Patient sync:      OpenMRS FHIR → OpenELIS FHIR, Odoo, and the corrections of
                        their names, birth dates and sex, also to the MPI and the RIS
  2. Order routing:     OpenMRS ServiceRequest → FHIR store of OpenELIS, or RIS
  3. Result routing:    OpenELIS results → OpenMRS (app.lab_results)
  4. Retries:           items of any origin whose back-off has elapsed
  5. Patient review:    one page of all the patients of OpenMRS, and then the next

Each cycle reads the latest items and skips the ones already delivered (Redis
sets) or already waiting in the retry queue. An item is marked as delivered only
once its target accepted it. Audit rows and retries are handled by app.delivery.
Orders and results are read from the last one seen: there can be more of them in
one cycle than a page of the latest holds.
"""
import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from functools import partial
from typing import Awaitable, Callable

import httpx
import redis.asyncio as aioredis

from app.config import POLL_INTERVAL_S, REDIS_URL, is_deployed
from app.services import demographics, full_name, odoo, openelis, openmrs, patient_mrn, ris
from app.db import audit, retry_queue
from app import bus, bus_consumer, delivery, lab_results
from app.delivery import Route
from app.translators.imaging_order import to_imaging_order_event
import app.state as state

log = logging.getLogger("hub.worker")

# Redis sets of what was delivered, with a 7-day TTL — survive restarts.
# Without REDIS_URL nothing is remembered and every cycle sends again.
_DEDUP_TTL = 7 * 24 * 3600   # 7 days in seconds
_redis: aioredis.Redis | None = None


def _get_redis() -> aioredis.Redis | None:
    global _redis
    if _redis is None and REDIS_URL:
        _redis = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis


async def _is_delivered(key: str, value: str) -> bool:
    """True if value is in the delivered set. Raises if Redis is down: sending
    without knowing would create duplicates."""
    r = _get_redis()
    if r is None:
        return False
    full_key = f"hub:dedup:{key}"
    # Keep the set alive as long as its items are still listed upstream.
    await r.expire(full_key, _DEDUP_TTL)
    return bool(await r.sismember(full_key, value))


async def _mark_delivered(key: str, value: str) -> None:
    r = _get_redis()
    if r is None:
        return
    full_key = f"hub:dedup:{key}"
    try:
        await r.sadd(full_key, value)
        await r.expire(full_key, _DEDUP_TTL)
    except Exception as exc:
        # The write itself is done; failing here would make it a retry.
        log.error("%s/%s delivered but not marked, it may be sent twice: %s",
                  key, value, exc)


async def _register_patient(p: dict, oe_id: str | None) -> None:
    """Announce the patient to the MPI, whose bus consumer does the upsert.

    Full demographics are included so MPI can create or update the master
    record without any direct HTTP call back to this service.
    """
    demo = demographics(p)
    published = await bus.publish("patient.registered", {
        "omrs_id":   p.get("id", ""),
        "oe_id":     oe_id,
        "mrn":       patient_mrn(p),
        "firstname": demo["firstname"],
        "lastname":  demo["lastname"],
        "birthdate": demo["birthdate"],
        "sex":       demo["sex"],
    })
    if published:
        await _mark_delivered("patients-mpi", p.get("id", ""))


# ── routes ────────────────────────────────────────────────────────────────────
# send() looks the adapter up at call time, on_delivered() marks first: a crash
# after that loses an event at worst, not the "already sent" information.

async def _patient_in_openelis(pid: str, p: dict, oe_id: str) -> None:
    await _mark_delivered("patients", pid)
    await _register_patient(p, oe_id)


async def _patient_in_odoo(pid: str, p: dict, odoo_id: str) -> None:
    await _mark_delivered("patients-odoo", pid)
    await bus.publish("odoo.patient.synced", {
        "omrs_id":  pid,
        "odoo_id":  odoo_id,
        "mrn":      patient_mrn(p),
    })


async def _send_to_openelis(p: dict) -> str:
    """The patient may be there already, and the hub have forgotten it: after a week
    without contact, or with a backup."""
    oe_id = await openelis.upsert_patient(p)
    await openelis.correct_patient(oe_id, p)
    return oe_id


async def _send_to_odoo(p: dict) -> str:
    odoo_id = await odoo.upsert_patient(p)
    await _correct_in_odoo(p)
    return odoo_id


async def _correct_in_openelis(p: dict) -> str:
    try:
        known = await openelis.get_linked_patient(p["id"])
    except LookupError as exc:
        raise delivery.NotSupported(str(exc)) from exc
    return "corrected" if await openelis.correct_patient(known["id"], p) else "the same"


async def _correct_in_odoo(p: dict) -> str:
    return "corrected" if await _own_number(p) and await odoo.correct_patient(p) else "the same"


async def _corrected(pid: str, _p: dict, outcome: str, direction: str) -> None:
    if outcome == "corrected":
        await audit.log_event("patient_corrected", "Patient", pid, direction, "ok")


# Where an order goes, by the class OpenMRS gives to what is ordered:
# (profile, delivery route).
_DEPARTMENTS = {
    "Test":   ("laboratory", "lab-orders"),
    "LabSet": ("laboratory", "lab-orders"),
    "Radiology/Imaging Procedure": ("imaging", "imaging-orders"),
}


async def _read_order(sr: dict) -> tuple[str, str]:
    concept = (await openmrs.get_order(sr["id"]))["concept"]
    return concept["display"], concept["conceptClass"]["name"]


def _department(sr: dict, concept_class: str) -> tuple[str | None, str | None, str | None]:
    """(profile, delivery route, why it goes nowhere) of an order."""
    profile, route = _DEPARTMENTS.get(concept_class, (None, None))
    refused = None
    if not route:
        refused = f"OpenMRS classes it as {concept_class}, which no department takes"
    elif route == "lab-orders" and not any(
            c.get("system") == "http://loinc.org" for c in sr["code"]["coding"]):
        # This class also holds what no laboratory does, such as an ECG.
        refused = "it has no LOINC code, by which OpenELIS knows its tests"
    return profile, route, refused


async def _route_order(oid: str, sr: dict, concept: tuple[str, str]) -> None:
    name, concept_class = concept
    profile, route, refused = _department(sr, concept_class)
    if profile and not is_deployed(profile):
        return
    if refused:
        await audit.log_event("order_not_routed", "ServiceRequest", oid, "omrs→hub",
                              "not_supported", f"{name}: {refused}")
    else:
        await delivery.deliver(route, oid, sr)
    await _mark_delivered("orders", oid)


async def _check_still_active(sr: dict) -> None:
    """A retry can come days after the order."""
    if (await openmrs.get_resource("ServiceRequest", sr["id"]))["status"] != "active":
        raise delivery.NotSupported("this order is no longer active in OpenMRS")


async def _send_lab_order(sr: dict) -> str:
    await _check_still_active(sr)
    if (await openmrs.get_order(sr["id"]))["urgency"] == "STAT":
        sr = {**sr, "priority": "stat"}
    openmrs_id = sr["subject"]["reference"].split("/")[-1]
    openmrs_patient = await openmrs.get_resource("Patient", openmrs_id)
    # Maybe not among the patients polled lately, or corrected since. If OpenELIS
    # does not have the patient yet, the retry will find it.
    await _take_in(openmrs_patient)
    patient = await openelis.get_linked_patient(openmrs_id)
    requester = sr.get("requester", {}).get("reference", "")
    prescriber = await openmrs.get_resource(*requester.split("/")) \
        if requester.startswith("Practitioner/") else None
    return await openelis.put_service_request(sr, patient, prescriber, openmrs_patient)


async def _order_in_openelis(oid: str, sr: dict, oe_id: str) -> None:
    state.orders_synced += 1
    await bus.publish("lab_order.routed", {
        "omrs_id": oid,
        "oe_id": oe_id,
    })


async def _send_imaging_order(sr: dict) -> str | None:
    """The RIS takes its orders from the bus: the event is the delivery."""
    await _check_still_active(sr)
    order   = await openmrs.get_order(sr["id"])
    patient = await openmrs.get_resource("Patient", sr["subject"]["reference"].split("/")[-1])
    await _take_in(patient)
    return await bus.publish("imaging_order.routed", to_imaging_order_event(sr, order, patient))


async def _order_in_ris(_oid: str, _sr: dict, _entry: str) -> None:
    state.orders_synced += 1


async def _route_stop(oid: str, order: dict, concept: tuple[str, str]) -> None:
    """Tell the department that has this order that the clinician ended it."""
    name, concept_class = concept
    _, route, refused = _department(order, concept_class)
    if not refused:
        await delivery.deliver(route.replace("orders", "stops"), oid, {**order, "name": name})
    await _mark_delivered("stops", oid)


async def _stop_lab_order(order: dict) -> bool:
    if not await openelis.withdraw_order(order["id"]):
        raise delivery.NotSupported(
            f"{order['name']}: stopped or changed in OpenMRS after OpenELIS took it. OpenELIS "
            "cannot cancel it from here: tell the laboratory")
    return True


async def _stop_imaging_order(order: dict) -> str | None:
    return await bus.publish("imaging_order.stopped", {"omrs_id": order["id"]})


async def _send_reports_again(merged: dict) -> str:
    """OpenMRS leaves the imaging reports of a patient that it merges in the record that is
    gone. Sent again, each one goes to the patient who has its order now."""
    gone, kept = merged["id"].split(" into ")
    try:
        patient = await openmrs.get_resource("Patient", kept)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (404, 410):
            raise
        patient = {"id": kept}      # merged in its turn: the next merge has its numbers
    # Read now: this may be a retry, and a number may have been given to somebody else.
    mrns = (await _first_owners(patient)).get(gone, [])

    async def theirs(order: dict) -> bool:
        if order["mrn"] in mrns and (merged.get("certain", True) or ris.is_about(order, patient, has_number=False)):
            return True
        # Somebody else may have this number: only the order says whose exam it is.
        ordered = order.get("openmrs_order_id")
        return bool(ordered and await openmrs.get_order_patient(ordered))

    # The RIS has the id of a patient without a number.
    for mrn in {gone, *mrns, *await past_numbers(gone, *await _all_in(gone))}:
        for order in await ris.get_completed_orders(mrn):
            if order["report"] and await theirs(order):
                await delivery.deliver("report-final", str(order["id"]), {"order_id": order["id"]})
    return "sent"


async def _reports_sent_again(both: str, _merged: dict, _result: str) -> None:
    await _mark_delivered("merged-patients", both)


async def _tell_the_mpi(merged: dict) -> str | None:
    retired, kept = merged["id"].split(" into ")
    return await bus.publish("patient.merge_seen", {
        "surviving_omrs_id": kept, "retired_omrs_id": retired})


async def _mpi_told(both: str, _merged: dict, _result: str) -> None:
    await _mark_delivered("merges-mpi", both)


# The keys double as names of the "hub:dedup:*" delivered sets.
delivery.ROUTES.update({
    "patients": Route(
        "Patient", "omrs→oe", "patient_synced", "patient_sync_failed",
        _send_to_openelis, _patient_in_openelis),
    "patients-odoo": Route(
        "Patient", "omrs→odoo", "patient_synced", "patient_sync_failed",
        _send_to_odoo, _patient_in_odoo),
    "corrections": Route(
        "Patient", "omrs→oe", None, "patient_correction_failed", _correct_in_openelis,
        partial(_corrected, direction="omrs→oe")),
    "corrections-odoo": Route(
        "Patient", "omrs→odoo", None, "patient_correction_failed", _correct_in_odoo,
        partial(_corrected, direction="omrs→odoo")),
    "merged-patients": Route(
        "Patient", "omrs→hub", "patient_merged", "merge_not_followed",
        _send_reports_again, _reports_sent_again),
    "merges-mpi": Route(
        "Patient", "omrs→mpi", "patient_merged", "merge_not_followed", _tell_the_mpi, _mpi_told),
    "orders": Route(
        "ServiceRequest", "omrs→hub", None, "order_not_routed", _read_order, _route_order),
    "lab-orders": Route(
        "ServiceRequest", "omrs→oe", "order_routed", "order_route_failed",
        _send_lab_order, _order_in_openelis),
    "imaging-orders": Route(
        "ServiceRequest", "omrs→ris", "order_routed", "order_route_failed",
        _send_imaging_order, _order_in_ris),
    "stops": Route(
        "ServiceRequest", "omrs→hub", None, "order_not_stopped", _read_order, _route_stop),
    "lab-stops": Route(
        "ServiceRequest", "omrs→oe", "order_stopped", "order_not_stopped", _stop_lab_order),
    "imaging-stops": Route(
        "ServiceRequest", "omrs→ris", "order_stopped", "order_not_stopped", _stop_imaging_order),
})


async def _deliver_new(kind: str, item: dict) -> bool:
    """Deliver a polled item unless it was already sent or awaits a retry."""
    rid = item.get("id", "")
    if await _is_delivered(kind, rid) or await retry_queue.refresh(kind, rid, item):
        return False
    return await delivery.deliver(kind, rid, item)


# ── poll stages ───────────────────────────────────────────────────────────────

async def _take_in(p: dict) -> bool:
    """Send a patient to who does not have it, and what changed to the others.
    True if OpenELIS has just got it."""
    pid, sent = p.get("id", ""), False
    version, changed = await _compare(p)
    # Independent targets: one being down does not hold back the others.
    if is_deployed("laboratory"):
        sent = await _send_or_correct("patients", "corrections", p, changed)
    if not await _is_delivered("patients-mpi", pid):
        # Not announced with its OpenELIS id above — do not make the MPI wait.
        await _register_patient(p, None)
    if is_deployed("erp"):
        await _send_or_correct("patients-odoo", "corrections-odoo", p, changed)
    if changed and await bus.publish("patient.corrected", {
            "omrs_id": pid, "at": time.time(), **_identity(p), "mrn": await _own_number(p)}):
        await _get_redis().hset(_SENT, pid, version)
    try:
        await _note_number(pid)
        await _follow_merges(p)
    except (LookupError, httpx.HTTPStatusError) as exc:     # never holds back the other patients
        log.warning("Patient %s: %s", pid, delivery.describe(exc))
    return sent


async def _send_or_correct(new: str, correction: str, p: dict, changed: bool) -> bool:
    """True if the target did not have this patient, and has just got it."""
    if not await _is_delivered(new, p.get("id", "")):
        return await _deliver_new(new, p)       # who is there already is corrected too
    if changed and not await retry_queue.refresh(correction, p["id"], p):
        await delivery.deliver(correction, p["id"], p)
    return False


# What was sent last of each patient, by OpenMRS id: a digest and the hospital number.
# OpenMRS does not change the date of a patient when only the name changes: they must
# be compared.
_SENT = "hub:patient-identity"
# Who had each hospital number first.
_NUMBERS = "hub:hospital-numbers"
# Followed by an OpenMRS id: the numbers of this patient that somebody else had first.
_REUSED = "hub:reused-numbers:"
# {OpenMRS id: internal number} of each patient, and the other way round. A record that was
# merged only says the internal number of the one it went into.
_RECORDS = "hub:internal-numbers"
# {OpenMRS id of a record that was merged: of the one it went into}, as it was last seen.
_MERGED = "hub:merged-records"
# Those whose merge was followed: the MPI told, the imaging reports sent again.
_FOLLOWED = "hub:followed-merges"


def _identity(p: dict) -> dict:
    return {"mrn": patient_mrn(p), "full_name": full_name(p), **demographics(p)}


async def _compare(p: dict) -> tuple[str, bool]:
    """(what to keep in _SENT, True if it is not what is there)."""
    r = _get_redis()
    if r is None:
        return "", False
    # A profile that is enabled again has missed the corrections made meanwhile.
    what = [_identity(p), is_deployed("laboratory"), is_deployed("erp")]
    version = f"{hashlib.sha256(json.dumps(what).encode()).hexdigest()} {patient_mrn(p)}"
    last = await r.hget(_SENT, p.get("id", ""))
    if last == version:
        return version, False
    problem = None
    if last and last.split(" ", 1)[1] != patient_mrn(p):
        problem = ("patient_number_changed",
                   "the MPI, the RIS and Odoo still have the previous hospital number")
    elif patient_mrn(p) and not await _own_number(p):
        problem = ("patient_number_reused",
                   "another patient had this hospital number before: the RIS and Odoo cannot "
                   "tell them apart, and show the name of the other one. Give this patient a "
                   "number of their own")
    if problem:
        await audit.log_event(problem[0], "Patient", p["id"], "omrs→hub", "failed", problem[1])
    return version, True


async def _own_number(p: dict) -> str:
    """The hospital number of a patient, "" if another patient had it before. The RIS
    and Odoo know a patient by this number only: they would correct the other one."""
    r, mrn = _get_redis(), patient_mrn(p)
    if r is None or not mrn:
        return mrn
    await _recall_numbers(r)
    await r.hsetnx(_NUMBERS, mrn, p["id"])
    if await r.hget(_NUMBERS, mrn) == p["id"]:
        return mrn
    await r.sadd(_REUSED + p["id"], mrn)
    return ""


async def _recall_numbers(r) -> None:
    """Version 0.7 did not note them, and Redis may have lost them: the MPI knows."""
    if await r.exists(_NUMBERS):
        return
    known = await bus_consumer._mpi_get("/api/crossref?system=openmrs")
    if known is None:
        raise RuntimeError("the MPI does not say who had each hospital number")
    if known:       # the oldest patient comes last
        await r.hset(_NUMBERS, mapping={x["first_mrn"]: x["system_id"] for x in known})


async def _first_owners(p: dict) -> dict[str, list[str]]:
    """Who else had a number of this patient first: {OpenMRS id: these numbers}."""
    numbers = [i["value"] for i in p.get("identifier", []) if i.get("value")]
    r = _get_redis()
    if r is None or len(numbers) < 2:
        return {}
    await _recall_numbers(r)
    had: dict[str, list[str]] = {}
    for mrn, first in zip(numbers, await r.hmget(_NUMBERS, numbers)):
        if first and first != p["id"]:
            had.setdefault(first, []).append(mrn)
    return had


async def past_numbers(*ids: str) -> set[str]:
    """The hospital numbers that these patients have, or had before."""
    r = _get_redis()
    if r is None:
        return set()
    await _recall_numbers(r)
    first = {mrn for mrn, who in (await r.hgetall(_NUMBERS)).items() if who in ids}
    return first.union(*[await r.smembers(_REUSED + who) for who in ids])


async def _follow_merges(p: dict) -> None:
    """The record that is kept in a merge has the hospital numbers of the others too."""
    owners = await _first_owners(p)
    await _note_number(*owners)     # one may have gone into another
    for first in owners:
        await _follow_merge(first, p["id"])


async def _follow_merge(gone: str, kept: str) -> None:
    both = f"{gone} into {kept}"        # which may be merged in its turn
    todo = [kind for kind, used in (("merges-mpi", True), ("merged-patients", is_deployed("imaging")))
            if used and not await _is_delivered(kind, both)]
    if not todo:
        return
    try:
        if await _who_has(gone) != kept:
            return      # the number was moved to another patient
        certain = True
    except LookupError:     # most likely, but a person must not be asked to confirm it in the MPI
        todo, certain = [kind for kind in todo if kind != "merges-mpi"], False
    for kind in todo:
        await _deliver_new(kind, {"id": both, "certain": certain})


async def _note_number(*ids: str) -> None:
    r = _get_redis()
    for pid in ids if r is not None else ():
        if not await r.hexists(_RECORDS, pid) and (number := await openmrs.get_internal_number(pid)):
            await r.hset(_RECORDS, mapping={pid: number, number: pid})


async def _who_has(record: str) -> str:
    """OpenMRS id of the patient who has what was in this record: itself if it was not
    merged. Raises LookupError when it went into one that the hub does not know."""
    r, steps = _get_redis(), [record]
    while (number := await openmrs.merged_into(steps[-1])) is not None:
        kept = await r.hget(_RECORDS, number)
        if kept is None or kept in steps:
            raise LookupError(f"a record was merged into the patient #{number} of OpenMRS, "
                              "whom the hub has not seen yet")
        steps.append(kept)
    await r.hdel(_MERGED, steps[-1])
    await r.srem(_FOLLOWED, steps[-1])      # restored: its next merge is another one
    if steps[1:]:
        await r.hset(_MERGED, mapping=dict(zip(steps, steps[1:])))
    return steps[-1]


async def _all_in(record: str) -> set[str]:
    """The records that went into this one, step by step, as they were last seen."""
    merged, found = await _get_redis().hgetall(_MERGED), {record}
    while more := {gone for gone, kept in merged.items() if kept in found} - found:
        found |= more
    return found - {record}


async def merged_records(p: dict) -> list[str]:
    """OpenMRS ids of the records that were merged into this one, step by step or at once.
    Raises LookupError when it is not certain that one of them was."""
    r = _get_redis()
    if r is None:
        return []
    owners = (await _first_owners(p)).keys()        # merged into this one, or the number moved
    await _note_number(p["id"], *owners)
    for first in owners:
        await _who_has(first)       # notes the steps: others may have gone into the same ones
    found = (await _all_in(p["id"]) | owners) - {p["id"]}
    return [gone for gone in sorted(found) if await _who_has(gone) == p["id"]]


async def _sync_patients() -> int:
    return sum([await _take_in(p) for p in await openmrs.get_recent_patients()])


# Where the next page of the review starts, and who was on the previous ones.
_review_at = 0
_listed: set[str] = set()


async def _review_patients() -> int:
    """Take in one page of all the patients: those that OpenMRS had before the hub, or
    got while it was stopped, and those whose name alone changed. Returns 1 if a part
    of the page is left for the next cycle."""
    global _review_at
    if not _review_at:
        _listed.clear()
    page, following = await openmrs.get_patients(_review_at)
    end = time.monotonic() + delivery.DRAIN_S
    for p in page:
        if time.monotonic() > end:
            return 1    # read again: an old copy would undo a newer correction
        await _take_in(p)
        _listed.add(p["id"])
    _review_at = following
    if not following:
        await _find_merges(end)
    return 0


async def _find_merges(end: float) -> None:
    """After a review: a patient that OpenMRS no longer lists was merged, or deleted. The
    number of this patient may say nothing: changed just before, or removed after."""
    r = _get_redis()
    if r is None:
        return
    for who in _listed.intersection(await r.hkeys(_MERGED)):    # restored, or merged since its page
        try:
            await _who_has(who)
        except (LookupError, httpx.HTTPStatusError) as exc:
            log.warning("Patient %s: %s", who, delivery.describe(exc))
    # What the MPI knows is in _NUMBERS too, when Redis was lost.
    known = {*await r.hkeys(_SENT), *await r.hvals(_NUMBERS)}
    for gone in known - _listed - await r.smembers(_FOLLOWED):
        if time.monotonic() > end:
            return      # the next review goes on
        try:
            await _note_number(gone)
            kept = await _who_has(gone)
            if kept != gone:
                await _follow_merge(gone, kept)
                await r.sadd(_FOLLOWED, gone)
        except (LookupError, httpx.HTTPStatusError) as exc:
            log.warning("Patient %s: %s", gone, delivery.describe(exc))


# Time of the latest item seen. The next cycle starts a little before it, for an
# item whose transaction ended after those of later ones.
_CURSOR   = "hub:cursor:"
_OVERLAP  = 600
_LOOKBACK = _DEDUP_TTL   # the first time


async def _read_cursor(key: str) -> float:
    r = _get_redis()
    seen = await r.get(_CURSOR + key) if r else None
    now = time.time()
    return min(float(seen), now) if seen else now - _LOOKBACK


async def _move_cursor(key: str, items: list[dict], latest: float) -> None:
    """To be called once all these items are taken in charge."""
    r = _get_redis()
    if r:
        await r.set(_CURSOR + key, max([latest, *(
            datetime.fromisoformat(i["meta"]["lastUpdated"]).timestamp() for i in items)]))


async def _sync_orders() -> int:
    """Read the new orders of OpenMRS and send each to its department.

    To stop an order, or to change it, OpenMRS ends it and records another one that
    replaces it: active when it is a change.
    """
    latest = await _read_cursor("orders")
    before = state.orders_synced
    orders = await openmrs.get_service_requests(latest - _OVERLAP)
    for sr in orders:
        for ended in sr.get("replaces", []):
            oid = ended["reference"].split("/")[-1]
            if await _is_delivered("orders", oid):
                await _deliver_new("stops", {"id": oid, "code": sr["code"]})
        if sr["status"] == "active":
            await _deliver_new("orders", sr)
    await _move_cursor("orders", orders, latest)
    return state.orders_synced - before


async def _sync_results() -> int:
    """Read the results validated or corrected in OpenELIS, announce them and send
    their reports to OpenMRS. The other services do not wait for OpenMRS: it refuses
    the tests that its dictionary does not have."""
    count = 0
    latest = await _read_cursor("results")
    results = await openelis.get_results(latest - _OVERLAP)
    for observation, report in results:
        version = lab_results.version_key(observation)
        if await _is_delivered("results", version):
            continue
        await bus.publish("lab_result.ready", {
            "oe_id": report["id"], "subject": report.get("subject", {}).get("reference"),
            "version": version})
        # One that awaits a retry will be read again then, with this version.
        if is_deployed("emr") and not await retry_queue.refresh("reports", report["id"], report):
            count += await delivery.deliver("reports", report["id"], report)
        await _mark_delivered("results", version)
    await _move_cursor("results", [o for o, _ in results], latest)
    return count


async def _report_rejected_orders() -> int:
    """The hub has delivered these orders, and OpenELIS has said no since."""
    count = 0
    for oid in await openelis.get_rejected_orders():
        if not await _is_delivered("orders-rejected", oid):
            await audit.log_event(
                "order_rejected", "ServiceRequest", oid, "oe→hub", "failed",
                "OpenELIS has no active test with this LOINC code, or the sex or the birth date of "
                "the patient is missing. The order is in its page Electronic Orders, as NonConforming")
            await _mark_delivered("orders-rejected", oid)
            count += 1
    return count


async def _retry() -> int:
    r = _get_redis()
    if r is not None:
        await r.ping()   # what cannot be marked as delivered would be sent twice
    return await delivery.drain()


# Stages whose last run failed: an outage is audited once, not every minute.
_failing: set[str] = set()


async def _stage(resource_type: str, run: Callable[[], Awaitable[int]]) -> int:
    """Run one stage so that its failure leaves the others alone.

    A failure here (source unreachable, Redis down) loses nothing: the items
    are not marked and the next cycle reads them again.
    """
    try:
        count = await run()
    except Exception as exc:
        state.errors += 1
        detail = delivery.describe(exc)
        log.error("Poll of %s failed: %s", resource_type or "retry queue", detail)
        if resource_type not in _failing:
            _failing.add(resource_type)
            await audit.log_event("poll_error", resource_type, status="failed", detail=detail)
        return 0
    _failing.discard(resource_type)
    return count


# The manual trigger can overlap the loop; two cycles at once would both see an
# item as new and send it twice.
_cycle = asyncio.Lock()


async def poll_once(requeue_failed: bool = False) -> dict:
    """Run one full sync cycle. Returns a summary dict.

    requeue_failed gives the items recorded as failed a new round, now.
    """
    summary = {"patients": 0, "orders": 0, "results": 0}
    async with _cycle:
        if requeue_failed:
            await retry_queue.requeue_failed(delivery.AUDITED_RETRIES)
        if is_deployed("emr"):
            summary["patients"] = await _stage("Patient", _sync_patients)
            if is_deployed("laboratory") or is_deployed("imaging"):
                summary["orders"]  = await _stage("ServiceRequest", _sync_orders)
            if is_deployed("laboratory"):
                summary["rejected"] = await _stage("Task", _report_rejected_orders)
        if is_deployed("laboratory"):
            summary["results"] = await _stage("DiagnosticReport", _sync_results)
        summary["waiting"] = await _stage("", _retry)
        # Last: the new orders and results do not wait for it.
        if is_deployed("emr") and "Patient" not in _failing:
            summary["waiting"] += await _stage("Patient list", _review_patients)
    log.info("Poll cycle done — %s", summary)
    return summary


async def poll_loop() -> None:
    """Main background task — runs forever, sleeps between cycles."""
    log.info("Worker started (interval=%ds)", POLL_INTERVAL_S)
    while True:
        pause = POLL_INTERVAL_S
        try:
            summary = await poll_once()
            if summary["waiting"]:      # a long queue, after an outage for example
                pause = 1
            state.patients_synced += summary["patients"]
            state.reports_synced  += summary["results"]
            state.last_poll_at     = datetime.now(timezone.utc).isoformat()
        except Exception as e:
            state.errors += 1
            log.error("Poll cycle error: %s", e)
            await audit.log_event("poll_error", status="failed", detail=str(e))
        await asyncio.sleep(pause)
