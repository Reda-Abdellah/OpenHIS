"""
Background polling worker.

Runs a continuous loop every POLL_INTERVAL_S seconds:
  1. Patient sync:      OpenMRS FHIR → OpenELIS FHIR, Odoo
  2. Order routing:     OpenMRS ServiceRequest → FHIR store of OpenELIS, or RIS
  3. Result routing:    OpenELIS DiagnosticReport → OpenMRS DiagnosticReport
  4. Retries:           items of any origin whose back-off has elapsed

Each cycle reads the latest items and skips the ones already delivered (Redis
sets) or already waiting in the retry queue. An item is marked as delivered only
once its target accepted it. Audit rows and retries are handled by app.delivery.
Orders cannot be read newest first: they are read from the last one seen.
"""
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable

import redis.asyncio as aioredis

from app.config import POLL_INTERVAL_S, REDIS_URL, is_deployed
from app.services import odoo, openelis, openmrs, patient_mrn
from app.db import audit, retry_queue
from app import bus, delivery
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


def _patient_demographics(fhir_patient: dict) -> dict:
    """Extract demographics from a FHIR Patient resource."""
    name = (fhir_patient.get("name") or [{}])[0]
    return {
        "firstname": (name.get("given") or [""])[0],
        "lastname":  name.get("family", ""),
        "birthdate": fhir_patient.get("birthDate"),
        "sex":       fhir_patient.get("gender"),
    }


async def _register_patient(p: dict, oe_id: str | None) -> None:
    """Announce the patient to the MPI, whose bus consumer does the upsert.

    Full demographics are included so MPI can create or update the master
    record without any direct HTTP call back to this service.
    """
    demo = _patient_demographics(p)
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


async def _route_order(oid: str, sr: dict, concept: tuple[str, str]) -> None:
    name, concept_class = concept
    profile, route = _DEPARTMENTS.get(concept_class, (None, None))
    if profile and not is_deployed(profile):
        return
    refused = None
    if not route:
        refused = f"OpenMRS classes it as {concept_class}, which no department takes"
    elif route == "lab-orders" and not any(
            c.get("system") == "http://loinc.org" for c in sr["code"]["coding"]):
        # This class also holds what no laboratory does, such as an ECG.
        refused = "it has no LOINC code, by which OpenELIS knows its tests"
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
    try:
        patient_id = await openelis.get_linked_patient_id(openmrs_id)
    except LookupError:
        # Not among the patients polled lately, maybe: the retry will find it.
        await _deliver_new("patients", await openmrs.get_resource("Patient", openmrs_id))
        raise
    requester = sr.get("requester", {}).get("reference", "")
    prescriber = await openmrs.get_resource(*requester.split("/")) \
        if requester.startswith("Practitioner/") else None
    return await openelis.put_service_request(sr, patient_id, prescriber)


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
    return await bus.publish("imaging_order.routed", to_imaging_order_event(sr, order, patient))


async def _order_in_ris(_oid: str, _sr: dict, _entry: str) -> None:
    state.orders_synced += 1


async def _send_result(dr: dict) -> bool:
    openmrs_id = await openelis.get_openmrs_id(dr)
    # OpenMRS accepts a report about a patient it does not have, and files it
    # under nobody.
    await openmrs.get_resource("Patient", openmrs_id)
    # It refuses a report based on a request that it does not have, and OpenELIS
    # makes a request of its own for each test.
    report = {k: v for k, v in dr.items() if k != "basedOn"}
    return await openmrs.post_diagnostic_report(
        {**report, "subject": {"reference": f"Patient/{openmrs_id}"}})


async def _result_in_openmrs(rid: str, dr: dict, _ok: bool) -> None:
    await _mark_delivered("reports", rid)
    await bus.publish("lab_result.ready", {
        "oe_id": rid,
        "subject": dr.get("subject", {}).get("reference"),
    })


# The keys double as names of the "hub:dedup:*" delivered sets.
delivery.ROUTES.update({
    "patients": Route(
        "Patient", "omrs→oe", "patient_synced", "patient_sync_failed",
        lambda p: openelis.upsert_patient(p), _patient_in_openelis),
    "patients-odoo": Route(
        "Patient", "omrs→odoo", "patient_synced", "patient_sync_failed",
        lambda p: odoo.upsert_patient(p), _patient_in_odoo),
    "orders": Route(
        "ServiceRequest", "omrs→hub", None, "order_not_routed", _read_order, _route_order),
    "lab-orders": Route(
        "ServiceRequest", "omrs→oe", "order_routed", "order_route_failed",
        _send_lab_order, _order_in_openelis),
    "imaging-orders": Route(
        "ServiceRequest", "omrs→ris", "order_routed", "order_route_failed",
        _send_imaging_order, _order_in_ris),
    "reports": Route(
        "DiagnosticReport", "oe→omrs", "result_routed", "result_route_failed",
        _send_result, _result_in_openmrs),
})


async def _deliver_new(kind: str, item: dict) -> bool:
    """Deliver a polled item unless it was already sent or awaits a retry."""
    rid = item.get("id", "")
    if await _is_delivered(kind, rid) or await retry_queue.refresh(kind, rid, item):
        return False
    return await delivery.deliver(kind, rid, item)


# ── poll stages ───────────────────────────────────────────────────────────────

async def _sync_patients() -> int:
    count = 0
    for p in await openmrs.get_recent_patients():
        # Independent targets: one being down does not hold back the others.
        if is_deployed("laboratory"):
            count += await _deliver_new("patients", p)
        if not await _is_delivered("patients-mpi", p.get("id", "")):
            # Not announced with its OpenELIS id above — do not make the MPI wait.
            await _register_patient(p, None)
        if is_deployed("erp"):
            await _deliver_new("patients-odoo", p)
    return count


# Time of the latest order seen. The next cycle starts a little before it, for an
# order whose transaction ended after those of later ones.
_ORDERS_CURSOR   = "hub:cursor:orders"
_ORDERS_OVERLAP  = 600
_ORDERS_LOOKBACK = _DEDUP_TTL   # the first time


async def _sync_orders() -> int:
    """Read the new orders of OpenMRS and send each to its department."""
    r = _get_redis()
    seen = await r.get(_ORDERS_CURSOR) if r else None
    now = time.time()
    latest = min(float(seen), now) if seen else now - _ORDERS_LOOKBACK
    before = state.orders_synced
    for sr in await openmrs.get_service_requests(latest - _ORDERS_OVERLAP):
        if sr["status"] == "active":
            await _deliver_new("orders", sr)
        latest = max(latest, datetime.fromisoformat(sr["meta"]["lastUpdated"]).timestamp())
    if r:
        await r.set(_ORDERS_CURSOR, latest)
    return state.orders_synced - before


async def _sync_results() -> int:
    count = 0
    for dr in await openelis.get_completed_reports():
        count += await _deliver_new("reports", dr)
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

    requeue_failed gives the items that exhausted their retries a new round.
    """
    summary = {"patients": 0, "orders": 0, "results": 0}
    async with _cycle:
        if requeue_failed:
            await retry_queue.requeue_exhausted()
        if is_deployed("emr"):
            summary["patients"] = await _stage("Patient", _sync_patients)
            if is_deployed("laboratory") or is_deployed("imaging"):
                summary["orders"]  = await _stage("ServiceRequest", _sync_orders)
            if is_deployed("laboratory"):
                summary["results"] = await _stage("DiagnosticReport", _sync_results)
                summary["rejected"] = await _stage("Task", _report_rejected_orders)
        summary["retried"] = await _stage("", _retry)
    log.info("Poll cycle done — %s", summary)
    return summary


async def poll_loop() -> None:
    """Main background task — runs forever, sleeps between cycles."""
    log.info("Worker started (interval=%ds)", POLL_INTERVAL_S)
    while True:
        try:
            summary = await poll_once()
            state.patients_synced += summary["patients"]
            state.reports_synced  += summary["results"]
            state.last_poll_at     = datetime.now(timezone.utc).isoformat()
        except Exception as e:
            state.errors += 1
            log.error("Poll cycle error: %s", e)
            await audit.log_event("poll_error", status="failed", detail=str(e))
        await asyncio.sleep(POLL_INTERVAL_S)
