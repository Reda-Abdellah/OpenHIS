"""Hub-mediated context reads for native services.

Native services must not talk to OpenELIS/OpenMRS directly (adapter
rule): this surface performs the read through the hub's single adapter
and writes an audit row. Machine-to-machine; ``admin`` is accepted for
operator debugging.

``/lab-results/{report_id}``, for the hl7 gateway, which sends it to the software
of the site. Role ``internal-sync`` (same pattern as the /api/events ingest gates,
T-06). 404: the report is gone. 409: the laboratory is correcting it. 422: it
cannot be sent as it is, and why. 503: not read, try again.

``/patients/{openmrs_id}/...``, for the patient portal: one patient's record,
reduced to what the portal shows. Role ``patient-context``, which opens nothing
else. A failure must never read as "nothing on record": 503 when a system could
not be read, 409 when it is not certain who the patient is in that system.

``/counts``, for the analytics dashboard: numbers only, nothing about any one
patient. Role ``platform-counts``. Answers 200 with ``null`` for each number it
could not read.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Awaitable

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from openhis_sdk.auth import require_roles
from redis.exceptions import RedisError

from app import lab_results, worker
from app.concepts import Refused
from app.config import is_deployed
from app.db import audit
from app.delivery import NotSupported, describe
from app.services import openelis, openmrs, ris

log = logging.getLogger("hub.context")

router = APIRouter(prefix="/api/context", tags=["context"])

_GATE = [Depends(require_roles("internal-sync", "admin"))]


# The id ends up in upstream searches, where "," and "|" have a meaning.
RecordId = Annotated[str, Path(pattern="^[A-Za-z0-9-]+$")]


@router.get("/lab-results/{report_id}", dependencies=_GATE)
async def get_lab_results(report_id: RecordId) -> dict:
    """The results of one OpenELIS report and the patient they are about."""
    row = ("DiagnosticReport", report_id, "oe→hub")
    try:
        report = await lab_results.read_report(report_id)
    except NotSupported as exc:
        raise HTTPException(409, str(exc))
    except (Refused, LookupError) as exc:
        await audit.log_event("context_read_failed", *row, "failed", describe(exc))
        raise HTTPException(422, str(exc))
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("DiagnosticReport/%s not read: %s", report_id, describe(exc))
        raise HTTPException(503, describe(exc))
    if report is None:
        raise HTTPException(404, "this report is no longer in OpenELIS")
    await audit.log_event("context_read", *row, "ok")
    return report


PatientReader = Annotated[dict, Depends(require_roles("patient-context", "admin"))]


async def _read_patient(what: str, source: str, openmrs_id: str, claims: dict,
                        read: Awaitable[list[dict]]) -> list[dict]:
    """Await one audited read of a patient's record."""
    row = ("Patient", openmrs_id, f"{source}→hub")
    caller = claims.get("preferred_username") or claims.get("sub")
    try:
        found = await read
    except (httpx.HTTPError, RedisError, RuntimeError, ValueError, LookupError) as exc:
        log.warning("%s of Patient/%s not read: %s", what, openmrs_id, describe(exc))
        await audit.log_event("context_read_failed", *row, "failed",
                              f"{what} for {caller}: {describe(exc)}")
        if isinstance(exc, LookupError):
            raise HTTPException(409, f"Patient not identified with certainty: {what} withheld")
        raise HTTPException(503, f"{what} unavailable")
    await audit.log_event("context_read", *row, "ok", f"{len(found)} {what} for {caller}")
    return found


def _name(code: dict) -> str | None:
    """Label of a FHIR CodeableConcept. OpenELIS fills in the coding only."""
    return code.get("text") or (code.get("coding") or [{}])[0].get("display")


async def _lab_reports(openmrs_id: str) -> list[dict]:
    merged = await worker.merged_records(await openmrs.get_resource("Patient", openmrs_id))
    return await openelis.get_patient_reports(openmrs_id, merged)


@router.get("/patients/{openmrs_id}/lab-reports")
async def get_patient_lab_reports(openmrs_id: RecordId, claims: PatientReader) -> dict:
    """Final lab reports of one patient, and how many are still preliminary."""
    found = await _read_patient("lab reports", "oe", openmrs_id, claims,
                                _lab_reports(openmrs_id))
    final = [dr for dr in found if dr["status"] == "final"]
    return {
        "reports": [
            {
                "id":         dr["id"],
                "status":     dr["status"],
                "issued":     dr["issued"],
                "code":       _name(dr.get("code") or {}),
                "conclusion": dr.get("conclusion"),
            }
            for dr in final
        ],
        "pending": len(found) - len(final),
    }


@router.get("/patients/{openmrs_id}/appointments")
async def get_patient_appointments(openmrs_id: RecordId, claims: PatientReader) -> list[dict]:
    """The appointments of one patient for a year back and all the next ones,
    without the comments of the staff."""
    since = datetime.now(timezone.utc) - timedelta(days=365)
    found = await _read_patient("appointments", "omrs", openmrs_id, claims,
                                openmrs.get_appointments(openmrs_id, since))
    return [
        {
            "id":       a["uuid"],
            "date":     datetime.fromtimestamp(a["startDateTime"] / 1000, timezone.utc)
                        .isoformat(timespec="seconds"),
            "status":   a["status"],
            "service":  a["service"]["name"],
            "location": (a.get("location") or {}).get("name"),
        }
        for a in found
    ]


async def _imaging_orders(openmrs_id: str) -> list[dict]:
    # The RIS files a patient under one of the OpenMRS identifiers, not always
    # the one used to sign in, or under the OpenMRS id when there is none.
    mrns = await openmrs.get_patient_identifiers(openmrs_id) or [openmrs_id]
    # It keeps the number of the day of the exam.
    merged = await worker.merged_records(await openmrs.get_resource("Patient", openmrs_id))
    before = set(await worker.first_numbers(openmrs_id, *merged)) - set(mrns)
    return [o for mrn in [*mrns, *sorted(before)] for o in await ris.get_completed_orders(mrn)
            if await _is_about(o, openmrs_id, mrn not in before)]


async def _is_about(order: dict, openmrs_id: str, has_number: bool) -> bool:
    """Someone else may have this number now, or have had it."""
    order_id = order.get("openmrs_order_id")
    if order_id and (ordered_for := await openmrs.get_order_patient(order_id)):
        about = ordered_for == openmrs_id
    else:
        about = ris.is_about(order, await openmrs.get_resource("Patient", openmrs_id), has_number)
    if not about:
        log.warning("RIS order %s left out: it is not about Patient/%s", order["id"], openmrs_id)
    return about


_ORDER_FIELDS  = ("id", "modality", "body_part", "status", "accession_number",
                  "created_at", "updated_at")
_REPORT_FIELDS = ("status", "impression", "recommendation", "finalized_at")


@router.get("/patients/{openmrs_id}/imaging")
async def get_patient_imaging(openmrs_id: RecordId, claims: PatientReader) -> list[dict]:
    """Completed imaging orders of one patient, with their published report.
    The impression of a corrected report ends with its addenda."""
    orders = await _read_patient("imaging orders", "ris", openmrs_id, claims,
                                 _imaging_orders(openmrs_id))
    return [
        {k: o[k] for k in _ORDER_FIELDS}
        | ({"report": {k: o["report"][k] for k in _REPORT_FIELDS}} if o["report"] else {})
        for o in orders
    ]


# ── counts for the analytics dashboard: nothing about any one patient ────────

async def _patients_updated_today() -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return await openmrs.count_resources("Patient", _lastUpdated=f"ge{today}")


# name: (profile of the source, how to read it)
_COUNTS = {
    "patients":               ("emr", lambda: openmrs.count_resources("Patient")),
    "patients_updated_today": ("emr", _patients_updated_today),
    "active_visits":          ("emr", openmrs.count_active_visits),
    "lab_tests_pending":      ("laboratory", lambda: openelis.count_tests("ServiceRequest", "active")),
    "lab_tests_completed":    ("laboratory", lambda: openelis.count_tests("DiagnosticReport", "final")),
}


@router.get("/counts", dependencies=[Depends(require_roles("platform-counts", "admin"))])
async def get_counts() -> dict[str, int | None]:
    """One number per metric (audited hub read). ``null``: the source could not
    be read. Missing: this deployment does not run the source."""
    readers = {name: read for name, (profile, read) in _COUNTS.items() if is_deployed(profile)}
    results = await asyncio.gather(*(read() for read in readers.values()), return_exceptions=True)
    counts: dict[str, int | None] = {}
    for name, result in zip(readers, results):
        if isinstance(result, Exception):
            log.warning("Count %s unavailable: %s", name, describe(result))
            result = None
        counts[name] = result
    missing = [name for name, n in counts.items() if n is None]
    await audit.log_event(
        "context_read", "counts", "", "upstream→hub",
        "failed" if missing and len(missing) == len(counts) else "ok",
        detail=f"unavailable: {', '.join(missing)}" if missing else "",
    )
    return counts
