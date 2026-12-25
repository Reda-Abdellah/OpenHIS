"""
Background polling worker.

Runs a continuous loop every POLL_INTERVAL_S seconds:
  1. Patient sync:      OpenMRS FHIR → OpenELIS FHIR, Odoo
  2. Lab order routing: OpenMRS ServiceRequest → OpenELIS ServiceRequest
  3. Result routing:    OpenELIS DiagnosticReport → OpenMRS DiagnosticReport
  4. Retries:           items of any origin whose back-off has elapsed

There is no cursor: each cycle reads the latest items and skips the ones
already delivered (Redis sets) or already waiting in the retry queue. An item
is marked as delivered only once its target accepted it. Audit rows and
retries are handled by app.delivery.
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable

import redis.asyncio as aioredis

from app.config import POLL_INTERVAL_S, REDIS_URL, is_deployed
from app.services import openmrs, openelis, odoo
from app.db import audit, retry_queue
from app import bus, delivery
from app.delivery import Route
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


def _extract_mrn(fhir_patient: dict) -> str:
    """Extract MRN from FHIR Patient identifier array."""
    for ident in fhir_patient.get("identifier", []):
        type_code = (
            ident.get("type", {})
            .get("coding", [{}])[0]
            .get("code", "")
        )
        if type_code in ("MR", "MRN") or not type_code:
            return ident.get("value", "")
    return ""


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
        "mrn":       _extract_mrn(p),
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
        "mrn":      _extract_mrn(p),
    })


async def _order_in_openelis(oid: str, sr: dict, oe_id: str) -> None:
    await _mark_delivered("orders", oid)
    await bus.publish("lab_order.routed", {
        "omrs_id": oid,
        "oe_id": oe_id,
    })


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
        "ServiceRequest", "omrs→oe", "order_routed", "order_route_failed",
        lambda sr: openelis.create_service_request(sr), _order_in_openelis),
    "reports": Route(
        "DiagnosticReport", "oe→omrs", "result_routed", "result_route_failed",
        lambda dr: openmrs.post_diagnostic_report(dr), _result_in_openmrs),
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


async def _sync_orders() -> int:
    """Pick lab ServiceRequests from OpenMRS and route them to OpenELIS."""
    count = 0
    for sr in await openmrs.get_active_service_requests():
        count += await _deliver_new("orders", sr)
    return count


async def _sync_results() -> int:
    count = 0
    for dr in await openelis.get_completed_reports():
        count += await _deliver_new("reports", dr)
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
            if is_deployed("laboratory"):
                summary["orders"]  = await _stage("ServiceRequest", _sync_orders)
                summary["results"] = await _stage("DiagnosticReport", _sync_results)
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
            state.orders_synced   += summary["orders"]
            state.reports_synced  += summary["results"]
            state.last_poll_at     = datetime.now(timezone.utc).isoformat()
        except Exception as e:
            state.errors += 1
            log.error("Poll cycle error: %s", e)
            await audit.log_event("poll_error", status="failed", detail=str(e))
        await asyncio.sleep(POLL_INTERVAL_S)
