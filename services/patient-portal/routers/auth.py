import os
import httpx
from fastapi import APIRouter, HTTPException, Header
from auth import create_session, delete_session, record_login, validate_session
from svc_token import get_service_token

router = APIRouter(prefix="/api/auth", tags=["auth"])

OPENMRS_URL = os.environ.get("OPENMRS_URL", "http://openmrs:8080")
_FHIR       = f"{OPENMRS_URL}/openmrs/ws/fhir2/R4"
_HDR        = {"Accept": "application/fhir+json"}


@router.post("/login")
async def login(body: dict):
    mrn = (body.get("mrn") or "").strip()
    dob = (body.get("birthdate") or "").strip()
    if not mrn or not dob:
        raise HTTPException(400, "mrn and birthdate required")

    # Search OpenMRS FHIR for patient by MRN identifier
    try:
        token = await get_service_token()
        hdrs  = {**_HDR, "Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{_FHIR}/Patient",
                            params={"identifier": mrn, "_count": "1"},
                            headers=hdrs)
        r.raise_for_status()
        entries = r.json().get("entry", [])
    except Exception:
        # Says nothing about the answer given, so it is not counted as a failure.
        raise HTTPException(503, "Health records temporarily unavailable")

    patient    = entries[0]["resource"] if entries else {}
    stored_dob = (patient.get("birthDate") or "").strip()  # FHIR format: YYYY-MM-DD
    # The MRN must be the patient's as typed. FHIR search also matches forms like
    # "MRN-001,x", and each form would get its own count of failures.
    mrns = {v.casefold(): v for i in patient.get("identifier", [])
            if (v := i.get("value"))}
    ok   = mrn.casefold() in mrns and stored_dob == dob

    wait = record_login(mrn, ok)
    if wait:
        left = f"{-(-wait // 3600)} h" if wait > 3600 else f"{-(-wait // 60)} min"
        raise HTTPException(429, f"Too many failed sign-in attempts. Try again in {left}.",
                            headers={"Retry-After": str(wait)})
    if not ok:
        raise HTTPException(401, "Invalid credentials")

    patient_uuid = patient["id"]
    name_parts   = patient.get("name", [{}])[0]
    given        = " ".join(name_parts.get("given", []))
    family       = name_parts.get("family", "")
    patient_name = f"{given} {family}".strip() or mrn

    token = create_session(patient_uuid, mrns[mrn.casefold()], patient_name)
    return {"token": token, "patient_id": patient_uuid, "patient_name": patient_name}


@router.post("/logout")
async def logout(body: dict = None):
    token = ((body or {}).get("token") or "").strip()
    if token:
        delete_session(token)
    return {"status": "ok"}


@router.get("/validate")
async def validate_token(authorization: str = Header(default=None)):
    if not authorization:
        raise HTTPException(401, "No token provided")
    token   = authorization.replace("Bearer ", "").strip()
    session = validate_session(token)
    if not session:
        raise HTTPException(401, "Invalid or expired session")
    return {"valid": True, "patient_name": session.get("patient_name")}
