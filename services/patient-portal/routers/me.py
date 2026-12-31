import logging
import os
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException, Depends
from auth import require_auth
import proxy
from svc_token import get_service_token

log = logging.getLogger("portal.me")

# Router-level, because main.py exempts this prefix from the JWT middleware:
# a route added here is session-protected even if its handler forgets to ask.
router = APIRouter(prefix="/api/me", tags=["me"],
                   dependencies=[Depends(require_auth)])

OPENMRS_URL         = os.environ.get("OPENMRS_URL", "http://openmrs:8080")
INTEGRATION_HUB_URL = os.environ.get("INTEGRATION_HUB_URL", "http://integration-hub:8012")

_OMRS_FHIR = f"{OPENMRS_URL}/openmrs/ws/fhir2/R4"
_FHIR_HDR  = {"Accept": "application/fhir+json"}


def _hub_url(session: dict, what: str) -> str:
    """The hub reads the laboratory and the RIS for the portal: it knows who
    the patient is in each, and returns nothing about anybody else."""
    return f"{INTEGRATION_HUB_URL}/api/context/patients/{session['patient_id']}/{what}"


async def _fhir_get(url: str, params: dict = None) -> dict:
    """FHIR read. A failure is a 503, never an empty answer: to a patient,
    "no allergies" and "could not load allergies" are not the same thing."""
    try:
        token = await get_service_token()
        hdrs  = {**_FHIR_HDR, "Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(url, params=params, headers=hdrs)
            r.raise_for_status()
            return r.json()
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", "no response")
        log.warning("FHIR read failed: %s (%s)", type(e).__name__, status)
        raise HTTPException(503, proxy.UNAVAILABLE)


async def _fhir_get_or_none(url: str, params: dict = None) -> dict | None:
    try:
        return await _fhir_get(url, params)
    except HTTPException:
        return None


@router.get("")
async def get_me(session: dict = Depends(require_auth)):
    patient_uuid = session["patient_id"]
    data = await _fhir_get(f"{_OMRS_FHIR}/Patient/{patient_uuid}")
    if not data:
        raise HTTPException(503, proxy.UNAVAILABLE)

    name   = data.get("name", [{}])[0]
    given  = " ".join(name.get("given", []))
    family = name.get("family", "")
    return {
        "id":        patient_uuid,
        "mrn":       session.get("patient_mrn"),
        "firstname": given,
        "lastname":  family,
        "birthdate": data.get("birthDate"),
        "sex":       data.get("gender"),
    }


@router.get("/appointments")
async def get_appointments(session: dict = Depends(require_auth)):
    """Those that the staff gave in OpenMRS, a year back at most."""
    return await _fhir_get(_hub_url(session, "appointments"))


@router.get("/results")
async def get_results(session: dict = Depends(require_auth)):
    """Final lab reports."""
    return (await _fhir_get(_hub_url(session, "lab-reports")))["reports"]


@router.get("/imaging")
async def get_imaging(session: dict = Depends(require_auth)):
    """Completed imaging orders, with their report once it is published."""
    return await _fhir_get(_hub_url(session, "imaging"))


@router.get("/diagnoses")
async def get_diagnoses(session: dict = Depends(require_auth)):
    bundle = await _fhir_get(f"{_OMRS_FHIR}/Condition",
                             {"patient": session["patient_id"], "_count": "50"})
    return [
        {
            "id":          e["resource"].get("id"),
            "icd10code":   ((e["resource"].get("code") or {}).get("coding") or [{}])[0].get("code"),
            "description": (e["resource"].get("code") or {}).get("text"),
            "status":      (e["resource"].get("clinicalStatus") or {}).get("coding", [{}])[0].get("code"),
            "createdat":   e["resource"].get("recordedDate"),
        }
        for e in bundle.get("entry", [])
    ]


@router.get("/allergies")
async def get_allergies(session: dict = Depends(require_auth)):
    bundle = await _fhir_get(f"{_OMRS_FHIR}/AllergyIntolerance",
                             {"patient": session["patient_id"], "_count": "50"})
    return [
        {
            "id":        e["resource"].get("id"),
            "substance": (e["resource"].get("code") or {}).get("text"),
            "reaction":  (((e["resource"].get("reaction") or [{}])[0]).get("manifestation") or [{}])[0].get("text"),
            "severity":  ((e["resource"].get("reaction") or [{}])[0]).get("severity"),
        }
        for e in bundle.get("entry", [])
    ]


@router.get("/summary")
async def get_summary(session: dict = Depends(require_auth)):
    """Dashboard counters. A counter is null when its source could not be read."""
    appointments = await _fhir_get_or_none(_hub_url(session, "appointments"))
    lab          = await _fhir_get_or_none(_hub_url(session, "lab-reports"))
    now = datetime.now(timezone.utc)
    upcoming = [a for a in appointments or []
                if a["status"] in ("Requested", "Scheduled") and datetime.fromisoformat(a["date"]) > now]
    return {
        "upcoming_appointments": None if appointments is None else len(upcoming),
        "pending_results":       None if lab is None else lab["pending"],
        "next_appointment":      {k: upcoming[0][k] for k in ("date", "service")} if upcoming else None,
    }
