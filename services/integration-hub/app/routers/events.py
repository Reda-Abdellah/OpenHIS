"""
Legacy event handlers — replaces fhir-bridge for the three event types
that are still emitted by services that survive Phase 5 cutover:

  POST /api/events/report-final      ← RIS (radiology report)
  POST /api/events/dicom-stored      ← Orthanc (DICOM instance stored)
  POST /api/events/ai-job-completed  ← AI controller (job result)

Each handler translates the payload to FHIR and pushes it to OpenMRS FHIR R4.
The event is stored before it is acknowledged: a 2xx means the hub has taken
charge of it, across restarts, and what cannot be fetched or pushed is retried
(app.delivery).
A radiology report goes to the patient of its OpenMRS order. The others are searched
by MRN. A report whose patient is not found is a failure to retry; an ImagingStudy
falls back to a placeholder reference.

Ingest endpoints are role-gated (T-06): callers must present a JWT carrying
"internal-sync" or "admin" (machine webhooks); report-final also accepts
"radiologist". In DEV_MODE the SDK dev-claims path supplies the admin role.
"""
import asyncio
import json

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends
from openhis_sdk.auth import require_roles
from openhis_sdk.identity import same_person
from app.services import demographics, openmrs
from app.token import get_service_token
from app.translators.diagnostic_report import (
    shorten_conclusion, to_fhir_conclusion_text, to_fhir_diagnostic_report_radiology)
from app.translators.imaging_study import to_fhir_imaging_study
from app.translators.observation import to_fhir_observation_from_ai
from app import bus, delivery, filing
from app.db import audit, report_ids, retry_queue
from app.delivery import Route

router = APIRouter(prefix="/api/events", tags=["events"])

_ORTHANC = "http://orthanc:8042"


# ── helpers ───────────────────────────────────────────────────────────────────

async def _get_json(url: str, headers: dict | None = None) -> dict:
    """GET a JSON document from the service that raised the event."""
    async with httpx.AsyncClient(timeout=8) as c:
        r = await c.get(url, headers=headers)
        r.raise_for_status()
        return r.json()


async def _hub_token() -> dict:
    return {"Authorization": f"Bearer {await get_service_token()}"}


async def _patient_ref(mrn_or_id: str) -> str:
    """OpenMRS id of the patient, or a placeholder when OpenMRS has no match."""
    found = await openmrs.find_patient_uuid(mrn_or_id)
    return found or (f"unknown-{mrn_or_id}" if mrn_or_id else "unknown")


async def _store(kind: str, resource_id: object, payload: dict) -> int | None:
    """Store an event before it is acknowledged. None when it does not say what
    it is about: there is nothing to retry."""
    return await delivery.accept(kind, str(resource_id), payload) if resource_id else None


# ── event handlers ────────────────────────────────────────────────────────────

@router.post("/report-final",
             dependencies=[Depends(require_roles("internal-sync", "radiologist", "admin"))])
async def on_report_final(payload: dict, bg: BackgroundTasks) -> dict:
    """RIS report finalised or amended → FHIR DiagnosticReport → OpenMRS."""
    entry = await _store("report-final", payload.get("order_id"), payload)
    bg.add_task(_handle_report_final, payload, entry)
    return {"status": "queued"}


async def _handle_report_final(payload: dict, entry: int | None = None) -> None:
    await audit.log_event("webhook_received", "DiagnosticReport", "", "ris→hub", "ok")
    if payload.get("order_id"):
        await delivery.deliver("report-final", str(payload["order_id"]), payload, entry=entry)
    else:
        await audit.log_event("fhir_push_failed", "DiagnosticReport", "", "hub→omrs",
                              "failed", "event without order_id")


async def _patient_of_report(report: dict) -> str:
    """The patient of the OpenMRS order. The MRN is the one of the day of the order: it may
    have been corrected since, and given to someone else."""
    if report.get("openmrs_order_id"):
        ordered_for = await openmrs.get_order_patient(report["openmrs_order_id"])
        if not ordered_for:
            raise LookupError("the order of this report is no longer in OpenMRS")
        return ordered_for
    patient = await openmrs.find_patient(report.get("mrn") or "")
    if not patient:
        raise LookupError("no patient in OpenMRS has the MRN of this report")
    if same_person({"lastname": report.get("patient_name"), "birthdate": report.get("birth_date")},
                   demographics(patient)) is False:
        raise LookupError("in OpenMRS, the MRN of this report is the one of another patient: "
                          "neither the name nor the birth date is the same")
    return patient["id"]


# Two events about one report must not both find it absent from OpenMRS.
_report_lock = asyncio.Lock()


async def _push_report(payload: dict) -> str:
    """File the current RIS report in OpenMRS, or update it if already there.

    The event only says which report: text, status and patient are read from
    the RIS at each attempt, so a late retry sends the latest version.
    """
    async with _report_lock:
        report = await _get_json(
            f"http://ris:8002/api/reports/order/{payload['order_id']}", await _hub_token())
        patient_uuid = await _patient_of_report(report)
        dr = to_fhir_diagnostic_report_radiology(report, patient_uuid)

        ris_id = str(report["id"])
        if len(dr["conclusion"] or "") > openmrs.CONCLUSION_MAX:
            dr = shorten_conclusion(dr, openmrs.CONCLUSION_MAX,
                                    await _file_conclusion_text(ris_id, dr))
        known = await report_ids.get(ris_id)
        if not known:
            for found in await openmrs.find_same_reports(dr):
                if not await report_ids.is_linked(found):   # else another RIS report's
                    known = found
        if not (known and await openmrs.update_resource({**dr, "id": known})):
            known = await openmrs.post_resource(dr)
        await report_ids.put(ris_id, known)
    return patient_uuid


async def _file_conclusion_text(ris_id: str, dr: dict) -> str:
    """File a conclusion too long for an OpenMRS report as an Observation, in
    place of the one of a previous version. Returns its OpenMRS id."""
    key = f"{ris_id}/text"
    previous = await report_ids.get(key)
    text_id = await filing.observation(to_fhir_conclusion_text(dr))
    if previous:
        await openmrs.delete_resource("Observation", previous)
    await report_ids.put(key, text_id)
    return text_id


async def _report_delivered(_id: str, payload: dict, patient_ref: str) -> None:
    await bus.publish("radiology.report.ready", {
        "order_id": payload.get("order_id"),
        "patient_id": patient_ref,
    })


@router.post("/dicom-stored",
             dependencies=[Depends(require_roles("internal-sync", "admin"))])
async def on_dicom_stored(payload: dict, bg: BackgroundTasks) -> dict:
    """Orthanc stored DICOM instance → FHIR ImagingStudy → OpenMRS."""
    entry = await _store("dicom-stored", payload.get("instanceId"), payload)
    bg.add_task(_handle_dicom_stored, payload, entry)
    return {"status": "queued"}


async def _handle_dicom_stored(payload: dict, entry: int | None = None) -> None:
    await audit.log_event("webhook_received", "ImagingStudy", "", "orthanc→hub", "ok")
    if payload.get("instanceId"):
        await delivery.deliver("dicom-stored", payload["instanceId"], payload, entry=entry)


async def _load_series(series_id: str) -> tuple[dict, str]:
    """An Orthanc series with its study-level tags merged in, and the MRN."""
    series = await _get_json(f"{_ORTHANC}/series/{series_id}")
    patient_tags: dict = {}
    if series.get("ParentStudy"):
        study = await _get_json(f"{_ORTHANC}/studies/{series['ParentStudy']}")
        patient_tags = study.get("PatientMainDicomTags", {})
        series["StudyMainDicomTags"] = study.get("MainDicomTags", {})
    # PatientID in DICOM is typically the MRN
    return series, patient_tags.get("PatientID", "")


async def _resolve_instance(payload: dict) -> tuple[str, dict, str]:
    instance = await _get_json(f"{_ORTHANC}/instances/{payload['instanceId']}")
    series_id = instance["ParentSeries"]
    return series_id, *await _load_series(series_id)


async def _instance_resolved(_id: str, _payload: dict, resolved: tuple[str, dict, str]) -> None:
    series_id, series, mrn = resolved
    # The study is in Orthanc whether or not OpenMRS takes it: consumers must
    # not wait for the push below.
    await bus.publish("dicom.stored", {
        "study_uid": series.get("MainDicomTags", {}).get("StudyInstanceUID", ""),
        "patient_id": mrn,
        "modality": series.get("MainDicomTags", {}).get("Modality", ""),
    })
    # One retry per series: it re-reads the series, so it covers every instance
    # stored in the meantime.
    push = {"series_id": series_id}
    if not await retry_queue.refresh("imaging-study", series_id, push):
        await delivery.deliver("imaging-study", series_id, push)


async def _push_imaging_study(payload: dict) -> str:
    series, mrn = await _load_series(payload["series_id"])
    study = to_fhir_imaging_study(series, await _patient_ref(mrn))
    try:
        return await openmrs.post_resource(study)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404 and "Unknown resource type" in exc.response.text:
            raise delivery.NotSupported("this OpenMRS has no ImagingStudy resource") from exc
        raise


@router.post("/ai-job-completed",
             dependencies=[Depends(require_roles("internal-sync", "admin"))])
async def on_ai_job_completed(payload: dict, bg: BackgroundTasks) -> dict:
    """AI controller job completed → FHIR Observation → OpenMRS."""
    entry = await _store("ai-job", payload.get("job_id"), payload)
    bg.add_task(_handle_ai_job, payload, entry)
    return {"status": "queued"}


async def _handle_ai_job(payload: dict, entry: int | None = None) -> None:
    await audit.log_event("webhook_received", "Observation", "", "ai-controller→hub", "ok")
    if payload.get("job_id"):
        await delivery.deliver("ai-job", payload["job_id"], payload, entry=entry)


async def _fetch_ai_job(payload: dict) -> dict:
    job = await _get_json(
        f"http://ai-controller:8000/api/jobs/{payload['job_id']}", await _hub_token())
    job["result_summary"] = json.loads(job["result_summary"] or "{}")
    if job["result_summary"].get("demonstration") is not False:
        raise delivery.NotSupported(
            "the findings of a demonstration pipeline are random: they go no further")
    return job


async def _ai_job_fetched(job_id: str, _payload: dict, job: dict) -> None:
    await bus.publish("ai.result.ready", {
        "job_id": job_id,
        "pipeline_id": job.get("pipeline_id"),
        "patient_id": job.get("patient_id"),
    })
    if job["to_openmrs"]:
        await delivery.deliver("ai-observation", job_id, {"job_id": job_id})


_ai_lock = asyncio.Lock()


async def _push_ai_result(payload: dict) -> str:
    """File the result in OpenMRS, once. The job is read again at each attempt: the
    site can switch its pipeline off in the meantime."""
    key = f"ai/{payload['job_id']}"
    async with _ai_lock:
        filed = await report_ids.get(key)
        if filed:
            return filed
        job = await _fetch_ai_job(payload)
        if not job["to_openmrs"]:
            raise delivery.NotSupported("this pipeline does not send its results to OpenMRS")
        patient_uuid = await openmrs.find_patient_uuid(job["patient_id"] or "")
        if not patient_uuid:
            raise LookupError("no patient in OpenMRS has the patient ID of these images")
        try:
            observation = to_fhir_observation_from_ai(job, patient_uuid)
        except ValueError as exc:
            raise delivery.NotSupported(str(exc)) from exc
        filed = await filing.observation(observation)
        await report_ids.put(key, filed)
    return filed


# ── delivery routes ───────────────────────────────────────────────────────────

delivery.ROUTES.update({
    "report-final": Route(
        "DiagnosticReport", "hub→omrs", "fhir_pushed", "fhir_push_failed",
        _push_report, _report_delivered),
    "dicom-stored": Route(
        "ImagingStudy", "orthanc→hub", None, "dicom_fetch_failed",
        _resolve_instance, _instance_resolved),
    "imaging-study": Route(
        "ImagingStudy", "hub→omrs", "fhir_pushed", "fhir_push_failed",
        _push_imaging_study),
    "ai-job": Route(
        "Observation", "ai-controller→hub", None, "ai_fetch_failed",
        _fetch_ai_job, _ai_job_fetched),
    "ai-observation": Route(
        "Observation", "hub→omrs", "fhir_pushed", "fhir_push_failed",
        _push_ai_result),
})
