"""
OpenMRS client — FHIR R4 access.

Fetches patients and ServiceRequests from OpenMRS FHIR R4, and writes
DiagnosticReports and Observations back to OpenMRS.

Every function except health_check() raises when the call failed (adapter
contract §6): an empty list or None means OpenMRS answered and had nothing.
"""
import logging
import re
from datetime import datetime, timezone
from typing import Optional
import httpx
from app.config import OPENMRS_URL
from app.services import created_id, next_page
from app.token import get_service_token

log = logging.getLogger("hub.openmrs")

CONCLUSION_MAX = 1024   # characters OpenMRS keeps of a DiagnosticReport conclusion

_FHIR = f"{OPENMRS_URL}/openmrs/ws/fhir2/R4"
_REST = f"{OPENMRS_URL}/openmrs/ws/rest/v1"
_HDR  = {"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"}


async def _auth_headers() -> dict:
    token = await get_service_token()
    return {**_HDR, "Authorization": f"Bearer {token}"}


async def health_check() -> bool:
    """Probe OpenMRS liveness without any credentials (DEF-001 fix).

    Deliberately does NOT call _auth_headers(): a Keycloak outage must not
    mask real upstream availability. The FHIR /metadata endpoint 302s to the
    login page in this deployment, so we probe /openmrs/health/started — the
    same unauthenticated endpoint the compose healthcheck uses
    (compose/profiles/emr.yml).
    """
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{OPENMRS_URL}/openmrs/health/started")
            return r.status_code == 200
    except Exception:
        return False


async def get_recent_patients(count: int = 100) -> list[dict]:
    """Return the most recently updated patients, sorted newest first."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{_FHIR}/Patient",
                        params={"_count": count, "_sort": "-_lastUpdated"},
                        headers=hdrs)
        r.raise_for_status()
        return [e["resource"] for e in r.json().get("entry", [])]


async def get_patients(start: int, count: int = 100) -> tuple[list[dict], int]:
    """(one page of all the patients, where the next one starts: 0 after the last)."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.get(f"{_FHIR}/Patient", headers=hdrs,
                        params={"_count": count, "_sort": "_id", "_getpagesoffset": start})
        r.raise_for_status()
        bundle = r.json()
    patients = [e["resource"] for e in bundle.get("entry", [])]
    following = start + len(patients)       # OpenMRS may be set up for smaller pages
    return patients, following if patients and following < bundle.get("total", 0) else 0


async def get_service_requests(since: float) -> list[dict]:
    """Return the orders recorded since then (epoch), whatever their status.

    OpenMRS refuses to search them by status or category, and ignores `_sort`:
    the oldest come first, so every page must be read.
    """
    hdrs = await _auth_headers()
    start = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    url, params = f"{_FHIR}/ServiceRequest", {"_lastUpdated": f"ge{start}", "_count": 100}
    orders: list[dict] = []
    async with httpx.AsyncClient(timeout=20) as c:
        while params:
            r = await c.get(url, params=params, headers=hdrs)
            r.raise_for_status()
            bundle = r.json()
            orders += [e["resource"] for e in bundle.get("entry", [])]
            url, params = _FHIR, next_page(bundle)
    return orders


async def get_resource(rtype: str, resource_id: str) -> dict:
    """Read one FHIR resource. Raises when OpenMRS does not have it."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_FHIR}/{rtype}/{resource_id}", headers=hdrs)
        r.raise_for_status()
        return r.json()


async def get_order(order_uuid: str) -> dict:
    """What the FHIR API leaves out of an order: the class of its concept, which
    tells the department it is for, how urgent it is, and what the clinician wrote."""
    hdrs = {**await _auth_headers(), "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_REST}/order/{order_uuid}",
                        params={"v": "custom:(urgency,laterality,clinicalHistory,instructions,"
                                     "commentToFulfiller,concept:(display,conceptClass:(name)))"},
                        headers=hdrs)
        r.raise_for_status()
        return r.json()


async def get_appointments(openmrs_id: str, since: datetime) -> list[dict]:
    """The appointments of a patient from this moment on, soonest first. They are
    in the appointment book of OpenMRS, which its FHIR API does not have."""
    hdrs = {**await _auth_headers(), "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(f"{_REST}/appointments/search", headers=hdrs, json={
            "patientUuid": openmrs_id, "startDate": since.isoformat(timespec="milliseconds")})
        r.raise_for_status()
    found = r.json()
    if any(a["patient"]["uuid"] != openmrs_id for a in found):
        raise LookupError("OpenMRS answered with the appointment of another patient")
    return sorted(found, key=lambda a: a["startDateTime"])


async def post_resource(resource: dict) -> str:
    """Create a FHIR resource in OpenMRS and return its OpenMRS id."""
    rtype = resource.get("resourceType", "Resource")
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(f"{_FHIR}/{rtype}", json=resource, headers=hdrs)
        if not r.is_success:
            log.warning(f"FHIR {rtype} → OpenMRS HTTP {r.status_code}: {r.text[:200]}")
        r.raise_for_status()
        log.info(f"FHIR {rtype} → OpenMRS HTTP {r.status_code}")
        return created_id(r, rtype)


async def update_resource(resource: dict) -> bool:
    """Replace a FHIR resource in OpenMRS. False when OpenMRS has none with this id."""
    rtype = resource["resourceType"]
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.put(f"{_FHIR}/{rtype}/{resource['id']}", json=resource, headers=hdrs)
        if r.status_code in (404, 410):
            return False
        if not r.is_success:
            log.warning(f"FHIR {rtype} → OpenMRS HTTP {r.status_code}: {r.text[:200]}")
        r.raise_for_status()
        return True


async def delete_resource(rtype: str, resource_id: str) -> None:
    """Void a FHIR resource in OpenMRS; one that is already gone is not an error."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.delete(f"{_FHIR}/{rtype}/{resource_id}", headers=hdrs)
        if r.status_code not in (404, 410):
            r.raise_for_status()


async def find_same_reports(report: dict) -> list[str]:
    """Return the ids of the DiagnosticReports OpenMRS already holds with the
    same patient, date and conclusion: how a report created by a call whose
    answer was lost is found again.
    """
    if not report.get("conclusion"):
        return []   # patient and date alone could designate another report
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_FHIR}/DiagnosticReport",
                        params={"patient": report["subject"]["reference"].split("/")[1],
                                "issued": report["issued"]},
                        headers=hdrs)
        r.raise_for_status()
    return [e["resource"]["id"] for e in r.json().get("entry", [])
            if e["resource"].get("conclusion") == report["conclusion"]]


async def _search(rtype: str, **params: str) -> list[dict]:
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_FHIR}/{rtype}", params=params, headers=hdrs)
        r.raise_for_status()
    return [e["resource"] for e in r.json().get("entry", [])]


async def find_same_observations(observation: dict) -> list[str]:
    """Return the ids of the Observations OpenMRS already holds with the same
    patient, concept, date, status and value."""
    date = observation["effectiveDateTime"]

    def content(o: dict) -> tuple:
        # OpenMRS files a date without a time at midnight.
        time = o["effectiveDateTime"][11:19] if len(date) == 10 else ""
        return (o["status"], o.get("valueQuantity", {}).get("value"), o.get("valueString"),
                time or "00:00:00")
    found = await _search(
        "Observation", patient=observation["subject"]["reference"].split("/")[1],
        code=observation["code"]["coding"][0]["code"], date=date)
    return [o["id"] for o in found if content(o) == content(observation)]


async def find_same_lab_reports(report: dict) -> list[str]:
    """Return the ids of the DiagnosticReports OpenMRS already holds with the same
    patient, LOINC code, status and results."""
    def content(r: dict) -> tuple:
        return r["status"], {ref["reference"].split("/")[-1] for ref in r.get("result", [])}
    loinc = [c["code"] for c in report["code"]["coding"] if c.get("system") == "http://loinc.org"]
    if not loinc:
        return []       # OpenMRS refuses it anyway
    found = await _search(
        "DiagnosticReport", patient=report["subject"]["reference"].split("/")[1],
        code=f"http://loinc.org|{loinc[0]}")
    return [r["id"] for r in found if content(r) == content(report)]


async def find_patient(identifier_value: str) -> Optional[dict]:
    """Return the OpenMRS patient who has a given identifier value.

    None when no patient carries it. Raises when several do: picking one would
    file a clinical document under the wrong patient.
    """
    if not identifier_value:
        return None
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_FHIR}/Patient",
                        params={"identifier": identifier_value},
                        headers=hdrs)
        r.raise_for_status()
        found = {e["resource"]["id"]: e["resource"] for e in r.json().get("entry", [])}
    if len(found) > 1:
        raise LookupError(f"{len(found)} OpenMRS patients share this identifier")
    return next(iter(found.values()), None)


async def find_patient_uuid(identifier_value: str) -> Optional[str]:
    """find_patient(), its id only."""
    return (await find_patient(identifier_value) or {}).get("id")


async def get_order_patient(order_uuid: str) -> Optional[str]:
    """Id of the patient of an order, None when OpenMRS no longer has the order."""
    try:
        order = await get_resource("ServiceRequest", order_uuid)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (404, 410):
            return None
        raise
    return order["subject"]["reference"].split("/")[-1]


async def _void_reason(rtype: str, uuid: str, what: str = "") -> Optional[dict]:
    """What the REST API still says of a record that the FHIR API calls gone."""
    hdrs = {**await _auth_headers(), "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_REST}/{rtype}/{uuid}",
                        params={"v": f"custom:(voided,auditInfo{what})"}, headers=hdrs)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        record = r.json()
    return record if record["voided"] else None


async def merged_into(patient_uuid: str) -> Optional[int]:
    """Internal number of the patient that this one was merged into, None if it was not."""
    gone = await _void_reason("patient", patient_uuid)
    said = gone and re.match(r"Merged with patient #(\d+)", gone["auditInfo"].get("voidReason") or "")
    return int(said[1]) if said else None


async def get_internal_number(patient_uuid: str) -> Optional[int]:
    """None when OpenMRS deleted this patient for good."""
    hdrs = {**await _auth_headers(), "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_REST}/patient/{patient_uuid}", params={"v": "custom:(patientId)"}, headers=hdrs)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["patientId"]


async def find_merged_observations(observation_uuid: str, patient_uuid: str) -> list[str]:
    """Ids that an Observation may have in the record of this patient since OpenMRS merged
    the one it was about: it makes a copy, and voids the first one."""
    gone = await _void_reason("obs", observation_uuid, ",concept:(uuid),obsDatetime,value")
    if not gone or not (gone["auditInfo"].get("voidReason") or "").startswith("Merged from patient"):
        return []
    date = datetime.strptime(gone["obsDatetime"], "%Y-%m-%dT%H:%M:%S.%f%z")
    found = await _search("Observation", patient=patient_uuid, code=gone["concept"]["uuid"],
                          date=date.isoformat(timespec="seconds"))
    return [o["id"] for o in found
            if gone["value"] in (o.get("valueQuantity", {}).get("value"), o.get("valueString"))]


async def find_concepts(source: str, code: str) -> list[dict]:
    """Return the concepts mapped to a code of an OpenMRS concept source:
    [{"uuid", "units", "datatype", "mappings"}]. The FHIR API does not give them.
    """
    hdrs = {**await _auth_headers(), "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_REST}/concept",
                        params={"source": source, "code": code,
                                "v": "custom:(uuid,units,datatype:(name),mappings:("
                                     "conceptMapType:(name),conceptReferenceTerm:(code)))"},
                        headers=hdrs)
        r.raise_for_status()
        return r.json()["results"]


async def get_patient_identifiers(patient_uuid: str) -> list[str]:
    """Return the distinct identifier values of a patient.

    Raises LookupError unless each of them leads back to this patient alone:
    another system files its records under one of these values.
    """
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{_FHIR}/Patient/{patient_uuid}", headers=hdrs)
        r.raise_for_status()
        values = {i["value"]: None for i in r.json().get("identifier", []) if i.get("value")}
    for value in values:
        if await find_patient_uuid(value) != patient_uuid:
            raise LookupError("an identifier of this patient leads to another one, or to nobody")
    return list(values)


async def count_resources(resource_type: str, **filters: str) -> int:
    """Number of FHIR resources that match, without reading them. Encounter and
    ServiceRequest have no `status` filter in OpenMRS: it answers 400."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_FHIR}/{resource_type}",
                        params={**filters, "_summary": "count"}, headers=hdrs)
        r.raise_for_status()
        return r.json()["total"]


async def count_active_visits() -> int:
    """Number of visits not ended yet. Only the REST API can filter on that."""
    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_REST}/visit",
                        params={"includeInactive": "false", "totalCount": "true",
                                "limit": 1, "v": "custom:(uuid)"},
                        headers={**hdrs, "Accept": "application/json"})
        r.raise_for_status()
        return r.json()["totalCount"]


async def close_sessions(username: str) -> int:
    """End the open sessions of a user (infra/openmrs/close-sessions.jsp).
    Returns how many there were."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{OPENMRS_URL}/openmrs/close-sessions.jsp",
                        params={"username": username}, headers=await _auth_headers())
        r.raise_for_status()
        return r.json()["closed"]
