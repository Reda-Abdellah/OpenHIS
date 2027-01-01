"""
OpenELIS client — FHIR R4 access.

OpenELIS Global 2 exposes its HAPI FHIR endpoint at
/OpenELIS-Global/fhir/ (no `/R4/` segment). It does NOT validate Keycloak
JWTs — the FHIR resource chain accepts HTTP Basic auth with an OpenELIS
local admin user. We use that directly; JWT introspection at the OE layer
is an upstream roadmap item and would belong in a realm-aware resource
server, not here.

Every function except health_check() raises when the call failed (adapter
contract §6): an empty list or None means OpenELIS answered and had nothing.
"""
import asyncio
import logging
import os
import re
import time
import uuid
from datetime import date, datetime, timezone
from typing import Iterable, Optional
import httpx
from app.services import created_id, mrn_identifier, next_page, patient_mrn
from app.config import OPENELIS_URL, OPENELIS_USER, OPENELIS_PASSWORD

log = logging.getLogger("hub.openelis")

_FHIR = f"{OPENELIS_URL}/OpenELIS-Global/fhir"
_HDR  = {"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"}
_PAGES = f"{OPENELIS_URL}/OpenELIS-Global/rest"
_AUTH = httpx.BasicAuth(OPENELIS_USER, OPENELIS_PASSWORD)


async def _auth_headers() -> dict:
    return dict(_HDR)


async def health_check() -> bool:
    """Probe the health endpoint of OpenELIS with no credentials (DEF-001).

    FHIR /metadata asks for a login, and sending Basic auth here would let a bad
    OPENELIS_PASSWORD masquerade as an upstream outage.
    """
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{OPENELIS_URL}/OpenELIS-Global/health")
            return r.status_code == 200
    except Exception:
        return False


async def upsert_patient(patient: dict) -> str:
    """
    Create a FHIR Patient in OpenELIS, linked to its OpenMRS id. One that is
    already linked is left as it is: an update erases what only the laboratory
    knows. A patient unknown to OpenMRS is searched by its MRN, and created or
    updated.
    Returns the OpenELIS patient id; raises on failure.
    """
    identifiers = patient.get("identifier", [])
    if not identifiers:
        raise ValueError("Patient has no identifier — OpenELIS cannot match it")

    openmrs_id = _openmrs_id(patient)
    if openmrs_id:
        linked = await _find_linked_patient(openmrs_id)
        if linked:
            return linked["id"]
        # OpenELIS answers 201 but creates nothing when an identifier has no
        # system, as is the case of those of OpenMRS.
        return await _create_patient({**patient, "identifier": [
            *(i for i in identifiers if i.get("system")),
            {"system": _LINK, "value": openmrs_id}, *_hospital_number(patient)]})

    number  = _hospital_number(patient)
    patient = {**patient, "identifier": [*identifiers, *number]}
    if number and (known := await _write_to_store_again(patient, "subjectNumber", number[0]["value"])):
        return known
    mrn    = mrn_identifier(patient)
    system = mrn.get("system", "")
    value  = mrn.get("value", "")
    search_param = f"{system}|{value}" if system else value

    hdrs = await _auth_headers()
    async with httpx.AsyncClient(timeout=15, auth=_AUTH) as c:
        r = await c.get(f"{_FHIR}/Patient",
                        params={"identifier": search_param},
                        headers=hdrs)
        r.raise_for_status()
        entries = r.json().get("entry", [])

        if entries:
            oe_id = entries[0]["resource"]["id"]
            patched = dict(patient)
            patched["id"] = oe_id
            r2 = await c.put(f"{_FHIR}/Patient/{oe_id}", json=patched, headers=hdrs)
            r2.raise_for_status()
            log.debug(f"OpenELIS Patient/{oe_id} updated")
            return oe_id
    return await _create_patient(patient)


async def _create_patient(patient: dict) -> str:
    # OpenELIS fails without a gender. Not sent on an update, where "unknown"
    # would erase the sex that the laboratory knows.
    patient = {"gender": "unknown", **patient}
    async with httpx.AsyncClient(timeout=15, auth=_AUTH) as c:
        r = await c.post(f"{_FHIR}/Patient", json=patient, headers=await _auth_headers())
        r.raise_for_status()
        oe_id = created_id(r, "Patient")
        if oe_id == "created":
            # OpenELIS answers 201 even when it refuses the patient; the reason
            # is in its own log only.
            raise RuntimeError("OpenELIS refused the patient, maybe for a name "
                               "with characters it is not set up to accept")
        await _wait_for_store(_id=oe_id)
        log.info(f"OpenELIS Patient/{oe_id} created")
        return oe_id


async def get_patient(oe_id: str) -> dict:
    async with httpx.AsyncClient(timeout=15, auth=_AUTH) as c:
        r = await c.get(f"{_FHIR}/Patient/{oe_id}", headers=await _auth_headers())
        r.raise_for_status()
        return r.json()


def _identity(patient: dict) -> tuple[str, str, str, str]:
    """(first names, family name, birth date, sex) of a FHIR Patient, "" for what
    it does not say."""
    name = (patient.get("name") or [{}])[0]
    sex = patient.get("gender")
    return (" ".join(name.get("given") or []), name.get("family") or "",
            patient.get("birthDate") or "", sex if sex in ("male", "female") else "")


async def _save(known: dict, identity: tuple[str, str, str, str]) -> None:
    """Write this name, birth date and sex in OpenELIS, which writes the patient in
    its FHIR store again.

    Through the requests of the patient page: an update by FHIR erases what only
    the laboratory knows. The page wants a sex: without one, the laboratory has never
    saved this patient, and there is nothing to erase.
    """
    first, last, born, sex = identity
    async with httpx.AsyncClient(timeout=30, auth=_AUTH) as c:
        async def page(path: str, **params: str) -> dict:
            r = await c.get(f"{_PAGES}/{path}", params=params)
            r.raise_for_status()
            return r.json()

        if not sex:
            r = await c.put(f"{_FHIR}/Patient/{known['id']}", headers=await _auth_headers(), json={
                **known, "gender": "unknown", "name": [{"family": last, "given": [first]}],
                **({"birthDate": born} if born else {})})
            r.raise_for_status()
            return
        guid = next(i["value"] for i in known["identifier"] if i.get("system") == _GUID)
        [found] = (await page("patient-search-results", guid=guid))["patientSearchResults"]
        form = await page("patient-details", patientID=found["patientID"])
        form |= {"firstName": first, "lastName": last, "gender": sex[0].upper()}
        if born != known.get("birthDate", ""):      # the page may know that it is not exact
            american = (await page("configuration-properties"))["DEFAULT_DATE_LOCALE"] == "en-US"
            form["birthDateForDisplay"] = date.fromisoformat(born).strftime(
                "%m/%d/%Y" if american else "%d/%m/%Y")
        r = await c.post(f"{_PAGES}/PatientManagement", json=form)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: the patient page of OpenELIS refuses this "
                               "patient. Save it there once: the page shows what is wrong")


async def correct_patient(oe_id: str, patient: dict) -> bool:
    """Give an OpenELIS patient the name, birth date and sex of this one, and keep
    what this one does not say. False if they are already the same, or if the
    laboratory merged or deleted this record."""
    known = await get_patient(oe_id)
    now, new = _identity(known), _identity(patient)
    first, last, born, sex = (a or b for a, b in zip(new, now))
    # OpenMRS may only know the year: less than the date that the laboratory may have.
    born = now[2] if now[2].startswith(new[2]) else f"{born}-01-01"[:10]
    wanted = (first, last, born, sex)
    if wanted == now:
        return False
    # Only the store says that a record is not active, and saving it makes it active again.
    if any(p.get("active") is False for p in await _in_store(_id=oe_id)):
        return False

    await _save(known, wanted)
    # The page answers 200 even when it refuses.
    if _identity(await get_patient(oe_id)) != wanted:
        raise RuntimeError("OpenELIS did not take the corrected name, birth date or sex")
    return True


# OpenELIS's own FHIR servlet handles only [Observation, Organization,
# Patient, Practitioner] — DiagnosticReports produced by the LIS surface
# ONLY on its backing FHIR store (write-through by RegisterFhirHooksTask;
# see compose/profiles/laboratory.yml::oe-fhir-store). Reads of lab
# results therefore target the store directly; it is unauthenticated but
# reachable only inside the compose network (nginx route is
# subnet-restricted).
_STORE = os.environ.get("OPENELIS_FHIR_STORE_URL", "http://oe-fhir-store:8080/fhir")
# Otherwise the store answers a repeated search from a cache for one minute.
_FRESH = {"Cache-Control": "no-cache"}

# OpenELIS gives each patient an id of its own and keeps few identifiers. The
# OpenMRS id goes in one of these, the "ST Number": it is the only link between
# the two records. The "Subject Number" is what its screens call "Unique Health ID
# number", next to the name of the patient.
_LINK   = "http://openelis-global.org/pat_stNumber"
_NUMBER = "http://openelis-global.org/pat_subjectNumber"
_GUID   = "http://openelis-global.org/pat_guid"


def _hospital_number(patient: dict) -> list[dict]:
    """The MRN of a patient as an identifier of OpenELIS. Empty if it has other
    characters than these: the laboratory could not save an order any more."""
    mrn = patient_mrn(patient)
    return [{"system": _NUMBER, "value": mrn}] if re.fullmatch(r"[-A-Za-z0-9/]+", mrn) else []


def _openmrs_id(patient: dict) -> Optional[str]:
    """OpenMRS id of a patient read from OpenMRS, or from the MPI (where it is
    a cross-reference). None when OpenMRS does not know the patient."""
    for i in patient.get("identifier", []):
        if i.get("system") == "urn:openhis:openmrs":
            return i.get("value")
    return patient.get("id")


async def _in_store(**search: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/Patient", params=search, headers=_FRESH)
        r.raise_for_status()
    return [e["resource"] for e in r.json().get("entry", [])]


async def _wait_for_store(**search: str) -> str:
    """OpenELIS answers before it writes a patient in its FHIR store. Until it has,
    the laboratory gets no order for this patient: raises, for the hub to try again."""
    for pause in (0.1, 0.2, 0.4, 0.8, 1.6, 0):
        if found := await _in_store(**search):
            return found[0]["id"]
        await asyncio.sleep(pause)
    raise RuntimeError("OpenELIS has the patient, but its FHIR store does not yet")


async def _write_to_store_again(patient: Optional[dict], field: str, number: str) -> Optional[str]:
    """A power cut may leave a patient in OpenELIS but not in its FHIR store, where the
    hub looks (DEF-115): saving it writes it there. Returns its id, None
    if OpenELIS has no patient with this number (and with the name of `patient`)."""
    async with httpx.AsyncClient(timeout=30, auth=_AUTH) as c:
        r = await c.get(f"{_PAGES}/patient-search", params={field: number})
        r.raise_for_status()
    # The search also gives the numbers that contain this one.
    found = [p for p in r.json() if p.get(field.replace("STN", "stN")) == number
             and (not patient or (p.get("firstName", ""), p.get("lastName", ""))
                  == _identity(patient)[:2])]
    if len(found) > 1:
        raise LookupError(f"OpenELIS has {len(found)} times the patient with this number")
    if not found:
        return None
    known = await get_patient(found[0]["guid"])     # what the hub creates has one id only
    await _save(known, _identity(known))
    return await _wait_for_store(_id=known["id"])


async def _find_linked_patient(openmrs_id: str) -> Optional[dict]:
    """The OpenELIS patient linked to this OpenMRS id. None if there is none.

    Raises when there are several: picking one could show a patient the results
    of another.
    """
    link = f"{_LINK}|{openmrs_id}"
    found = await _in_store(identifier=link)
    if not found and await _write_to_store_again(None, "STNumber", openmrs_id):
        found = await _in_store(identifier=link)
    found = [p for p in found
             if any(i.get("system") == _LINK and i.get("value") == openmrs_id
                    for i in p.get("identifier", []))]
    if len(found) > 1:
        raise LookupError(f"{len(found)} OpenELIS patients are linked to this OpenMRS patient")
    return found[0] if found else None


async def get_linked_patient(openmrs_id: str) -> dict:
    """The OpenELIS record of an OpenMRS patient. Raises LookupError when it is
    not certain who that is."""
    patient = await _find_linked_patient(openmrs_id)
    # OpenELIS deactivates a record that it merged into another one, or deleted.
    if patient is None or patient.get("active") is False:
        raise LookupError("no active OpenELIS patient is linked to this OpenMRS patient")
    return patient


async def get_patient_of(report: dict) -> dict:
    """The OpenELIS patient that a report is about."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/Patient/{report['subject']['reference'].split('/')[-1]}",
                        headers=_FRESH)
        r.raise_for_status()
        return r.json()


async def get_openmrs_id(report: dict) -> str:
    """OpenMRS id of the patient that an OpenELIS report is about. Raises
    LookupError when it is not certain who that is."""
    patient_id = report["subject"]["reference"].split("/")[-1]
    links = {i["value"] for i in (await get_patient_of(report)).get("identifier", [])
             if i.get("system") == _LINK}
    if len(links) != 1:
        raise LookupError("the OpenELIS patient of this report is linked to "
                          f"{'several' if links else 'no'} OpenMRS patient(s)")
    openmrs_id = links.pop()
    if (await get_linked_patient(openmrs_id))["id"] != patient_id:
        raise LookupError("this OpenMRS patient is linked to another OpenELIS patient")
    return openmrs_id


# OpenELIS imports the orders addressed to this organisation, every two minutes:
# remote.source.identifier in compose/profiles/laboratory.yml. It must be a UUID.
_LABORATORY = "818e57dd-ba84-593f-8e01-b0cf752f70c6"


def _is_uuid(value: str) -> bool:
    try:
        return bool(uuid.UUID(value))
    except ValueError:
        return False


async def put_service_request(sr: dict, patient: dict, prescriber: Optional[dict] = None,
                              openmrs_patient: Optional[dict] = None) -> str:
    """Give an OpenMRS lab order to OpenELIS, for this OpenELIS patient. Returns
    its id, the one it has in OpenMRS. prescriber is the Practitioner of OpenMRS.

    It goes to the FHIR store, the FHIR servlet of OpenELIS does not take orders.
    OpenELIS makes an order of its own from the Task, then accepts or rejects it.
    """
    oid = sr["id"]
    # What only makes sense inside OpenMRS is left out. So is the order number:
    # OpenELIS would keep it as the id by which it reads the order again.
    order = {k: v for k, v in sr.items()
             if k not in ("meta", "text", "encounter", "requester", "identifier")}
    order["subject"] = {"reference": f"Patient/{patient['id']}"}
    task = {"resourceType": "Task", "id": oid, "status": "requested", "intent": "order",
            "basedOn": [{"reference": f"ServiceRequest/{oid}"}], "for": order["subject"],
            "owner": {"reference": f"Organization/{_LABORATORY}"},
            "authoredOn": sr["meta"]["lastUpdated"]}
    resources = [{"resourceType": "Organization", "id": _LABORATORY, "name": "OpenELIS"}, order, task]
    if prescriber and _is_uuid(prescriber["id"]):     # OpenELIS fails on another id
        order["requester"] = task["requester"] = {"reference": f"Practitioner/{prescriber['id']}"}
        resources.append({k: v for k, v in prescriber.items()
                          if k in ("resourceType", "id", "active", "name", "telecom")})
    elif display := sr.get("requester", {}).get("display"):
        order["requester"] = {"display": display}
    entries = [{"resource": res, "request": {
        "method": "PUT", "url": f"{res['resourceType']}/{res['id']}"}} for res in resources]

    # With the order, OpenELIS imports what is new in the identifiers of the patient.
    # An update through its servlet would erase what only the laboratory knows.
    number = _hospital_number(openmrs_patient or {})
    if number and not any(i.get("system") == _NUMBER for i in patient["identifier"]):
        entries.append({
            "resource": {**patient, "identifier": [*patient["identifier"], *number]},
            "request": {"method": "PUT", "url": f"Patient/{patient['id']}",
                        "ifMatch": f'W/"{patient["meta"]["versionId"]}"'}})

    async with httpx.AsyncClient(timeout=15) as c:
        # Written once: a second time, OpenELIS would reject its own order as a duplicate.
        r = await c.get(f"{_STORE}/Task/{oid}", headers=_FRESH)
        if r.status_code == 404:
            r = await c.post(_STORE, headers=_HDR, json={
                "resourceType": "Bundle", "type": "transaction", "entry": entries})
        r.raise_for_status()
    return oid


async def withdraw_order(oid: str) -> bool:
    """Take back an order before OpenELIS imports it. False when it already has:
    OpenELIS reads each Task once."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/Task/{oid}", headers=_FRESH)
        if r.status_code == 404:
            return True
        r.raise_for_status()
        task = r.json()
        if task["status"] in ("cancelled", "rejected"):
            return True
        if task["status"] != "requested":
            return False
        r = await c.put(f"{_STORE}/Task/{oid}", json={**task, "status": "cancelled"},
                        headers={**_HDR, "If-Match": f'W/"{task["meta"]["versionId"]}"'})
        r.raise_for_status()
        return True


async def get_rejected_orders(count: int = 50) -> list[str]:
    """OpenMRS ids of the latest orders that OpenELIS rejected."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/Task", headers=_FRESH, params={
            "owner": f"Organization/{_LABORATORY}", "status": "rejected",
            "_count": count, "_sort": "-_lastUpdated"})
        r.raise_for_status()
        return [e["resource"]["id"] for e in r.json().get("entry", [])]


async def _read(rtype: str, rid: str) -> Optional[dict]:
    """None when the store does not have it."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/{rtype}/{rid}", headers=_FRESH)
        if r.status_code in (404, 410):
            return None
        r.raise_for_status()
        return r.json()


async def get_report(oe_id: str) -> Optional[dict]:
    """A report as it is now. None when it does not exist.

    What it refers to is read by id too, never with `_include`: the store does not
    link a report to what it receives after it, even when it has both.
    """
    return await _read("DiagnosticReport", oe_id)


async def get_specimen(report: dict) -> Optional[dict]:
    """The sample of a report. None when it names none, or one not written yet."""
    named = report.get("specimen")
    return await _read("Specimen", named[0]["reference"].split("/")[-1]) if named else None


def is_linked(patient: dict) -> bool:
    """Whether this OpenELIS patient comes from OpenMRS."""
    return any(i.get("system") == _LINK for i in patient.get("identifier", []))


def patient_number(patient: dict) -> str:
    """The number of an OpenELIS patient on its screens, "" if it has none."""
    return next((i["value"] for i in patient.get("identifier", [])
                 if i.get("system") == _NUMBER), "")


async def get_patient_reports(openmrs_id: str, merged: Iterable[str] = ()) -> list[dict]:
    """Final and preliminary lab reports of an OpenMRS patient, and of the records that
    OpenMRS has `merged` into this one: OpenELIS keeps theirs apart.
    Raises LookupError when it is not certain who the patient is in OpenELIS.
    """
    records: dict[str, dict] = {}
    for who in (openmrs_id, *merged):
        if record := await _find_linked_patient(who):
            records[record["id"]] = record
        elif who == openmrs_id:
            raise LookupError("no OpenELIS patient is linked to this OpenMRS patient")
    for record in records.values():
        # OpenELIS deactivates a record that it merged into another one, or deleted.
        if record.get("active") is False and not records.keys() & {
                link["other"]["reference"].split("/")[-1] for link in record.get("link", [])
                if link["type"] == "replaced-by"}:
            raise LookupError("OpenELIS deleted a record of this patient, or merged it into the one of "
                              "somebody else")
    reports = [dr for found in records for dr in await _reports_of(found)]
    return sorted(reports, key=lambda dr: dr["issued"] or "", reverse=True) if merged else reports


async def _reports_of(patient_id: str) -> list[dict]:
    """The newest first. OpenELIS dates the results and not the report: `issued` is then the
    date of the latest result."""
    url, params = f"{_STORE}/DiagnosticReport", {
        "patient": patient_id, "status": "final,preliminary",
        "_include": "DiagnosticReport:result", "_count": 200, "_sort": "-_lastUpdated"}
    found: list[dict] = []
    async with httpx.AsyncClient(timeout=15) as c:
        while params:
            r = await c.get(url, params=params, headers=_FRESH)
            r.raise_for_status()
            found += [e["resource"] for e in r.json().get("entry", [])]
            url, params = _STORE, next_page(r.json())
    reports = [f for f in found if f["resourceType"] == "DiagnosticReport"]
    issued  = {f["id"]: f.get("issued") for f in found if f["resourceType"] == "Observation"}
    for dr in reports:
        if not dr["subject"]["reference"].endswith(f"Patient/{patient_id}"):
            raise LookupError("the FHIR store answered with the report of another patient")
        dates = (issued.get(ref["reference"].split("/")[-1]) for ref in dr.get("result", []))
        dr.setdefault("issued", max(filter(None, dates), default=None))
    return reports


async def get_results(since: float) -> list[tuple[dict, dict]]:
    """The results validated since then (epoch), oldest first, corrections
    included: [(Observation, its DiagnosticReport)].

    They are searched by Observation: OpenELIS corrects a result by a new version
    of it, and leaves the report as it was.
    """
    start = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    url, params = f"{_STORE}/Observation", {
        "status": "final", "_lastUpdated": f"ge{start}", "_sort": "_lastUpdated",
        "_revinclude": "DiagnosticReport:result", "_count": 100}
    results: list[tuple[dict, dict]] = []
    async with httpx.AsyncClient(timeout=20) as c:
        while params:
            r = await c.get(url, params=params, headers=_FRESH)
            r.raise_for_status()
            found = [e["resource"] for e in r.json().get("entry", [])]
            report_of = {ref["reference"]: f for f in found
                         if f["resourceType"] == "DiagnosticReport" for ref in f.get("result", [])}
            results += [(f, report_of[f"Observation/{f['id']}"]) for f in found
                        if f"{f['resourceType']}/{f['id']}" in report_of]
            url, params = _STORE, next_page(r.json())
    return results


async def get_observations(report: dict) -> list[dict]:
    """The results of a report as they are now, without the cancelled ones."""
    ids = [ref["reference"].split("/")[-1] for ref in report.get("result", [])]
    if not ids:
        return []
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/Observation", headers=_FRESH,
                        params={"_id": ",".join(ids), "_count": len(ids)})
        r.raise_for_status()
    return [o for o in (e["resource"] for e in r.json().get("entry", []))
            if o["status"] != "cancelled"]


# Units of the catalogue by (LOINC code, name), and when it was read: it takes a
# second, and each of the 15 results of a blood count asks for it.
_units: tuple[float, dict[tuple, set]] = (0.0, {})
_UNITS_TTL = 60


async def get_unit(code: Optional[str], name: str) -> Optional[str]:
    """Unit of the results of this test, "" if they have none, None when it is
    not certain. OpenELIS leaves it out of a result that it keeps as text, such as
    those of the blood count.

    The code alone does not tell: two tests can share it, one in /mm3 and the
    other in %.
    """
    global _units
    read_at, units = _units
    if time.time() - read_at > _UNITS_TTL:
        async with httpx.AsyncClient(timeout=30, auth=_AUTH) as c:
            r = await c.get(f"{OPENELIS_URL}/OpenELIS-Global/rest/TestCatalog")
            r.raise_for_status()
        units = {}
        for test in r.json()["testCatalogList"]:
            units.setdefault((test.get("loinc"), test["localization"]["english"]),
                             set()).add(test["uom"])
        _units = (time.time(), units)
    found = units.get((code, name), set())
    if len(found) != 1:
        return None
    [unit] = found
    return "" if unit == "n/a" else unit


async def count_tests(resource_type: str, status: str) -> int:
    """Number of requested tests (ServiceRequest) or results (DiagnosticReport)
    with this status in OpenELIS's FHIR store.

    OpenELIS keeps a request `active` until its result is validated, and only
    then writes the report, as `final`: no report ever means "in progress".
    """
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{_STORE}/{resource_type}",
                        params={"status": status, "_summary": "count"})
        r.raise_for_status()
        return r.json()["total"]


async def close_sessions(username: str) -> int:
    """End the open sessions of a user (infra/openelis/close-sessions.jsp).
    Returns how many there were."""
    async with httpx.AsyncClient(timeout=15, auth=_AUTH) as c:
        r = await c.post(f"{OPENELIS_URL}/OpenELIS-Global/close-sessions.jsp",
                         data={"username": username})
        r.raise_for_status()
        return r.json()["closed"]
