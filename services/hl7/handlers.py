"""
Inbound HL7 messages: store, handle, acknowledge.

The ACK tells the sender what really happened, because it drops the message
once it reads AA:
    AA  stored and handled
    AE  stored, but handling failed: worth sending again
    AR  stored, but refused: sending it again unchanged is useless
"""
import asyncio
import datetime
import logging
import os
import re
import sqlite3
from datetime import timezone
from typing import NamedTuple, Optional
from weakref import WeakValueDictionary

import httpx
import redis.asyncio as aioredis

from builder import build_ack
from database import get_db
from parser import parse as hl7_parse

from openhis_sdk.bus import publish_event

log = logging.getLogger("hl7.handlers")

OPENMRS_URL  = os.environ.get("OPENMRS_URL",  "http://openmrs:8080")
MPI_BASE_URL = os.environ.get("MPI_BASE_URL", "http://mpi:8007")
REDIS_URL    = os.environ.get("REDIS_URL", "")

_FHIR   = f"{OPENMRS_URL}/openmrs/ws/fhir2/R4"
_REST   = f"{OPENMRS_URL}/openmrs/ws/rest/v1"
_HDR    = {"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"}
TIMEOUT = httpx.Timeout(8.0)

# Shipped with the OpenMRS image of the emr profile, same ids on every site.
_OPENMRS_ID_GENERATOR = "8549f706-7e85-4c1d-9424-217d50a2988b"  # Generator for OpenMRS ID
_FACILITY_VISIT       = "7b0f5697-27e3-40c4-8bae-f4049abfb4ed"


class ProcessingError(Exception):
    """Handling failed (AE). The text is shown to the sender and stored."""

    def __init__(self, text: str, http_status: int | None = None):
        super().__init__(text)
        self.http_status = http_status


class UnusableMessage(Exception):
    """The message cannot be handled as it is (AR)."""


class Receipt(NamedTuple):
    msg_id:   Optional[int]    # None when the message could not be stored
    msg_type: str
    code:     str              # AA | AE | AR
    ack:      str


async def _auth_headers() -> dict:
    from sa_token import get_service_token
    token = await get_service_token()
    return {**_HDR, "Authorization": f"Bearer {token}"}

_SEX_MAP = {"M": "male", "F": "female", "U": "unknown", "O": "other"}


# ── bus helper ────────────────────────────────────────────────────────────────

async def _bus_publish(event_type: str, payload: dict) -> None:
    """Publish an event to openhis:events, or raise ProcessingError."""
    if not REDIS_URL:
        raise ProcessingError("Event bus not configured (REDIS_URL)")
    client = aioredis.from_url(REDIS_URL, decode_responses=True,
                               socket_connect_timeout=5, socket_timeout=5)
    try:
        await publish_event(client, event_type, {"source": "hl7", **payload})
    except (aioredis.RedisError, OSError) as e:
        raise ProcessingError(f"Event bus unreachable ({type(e).__name__})") from e
    finally:
        await client.aclose()


# ── helpers ───────────────────────────────────────────────────────────────────

async def _request(system: str, method: str, url: str, **kwargs) -> dict:
    """Authenticated JSON call. Raises ProcessingError unless it succeeded."""
    try:
        hdrs = await _auth_headers()
    except httpx.HTTPError as e:
        raise ProcessingError(f"No service token from Keycloak ({type(e).__name__})") from e
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.request(method, url, headers=hdrs, **kwargs)
    except httpx.HTTPError as e:
        raise ProcessingError(f"{system} unreachable ({type(e).__name__})") from e
    if not r.is_success:
        raise ProcessingError(f"{system} answered HTTP {r.status_code}", r.status_code)
    try:
        return r.json()
    except ValueError as e:      # a login page, for example
        raise ProcessingError(f"{system} did not answer JSON") from e


async def _fhir_post(resource: dict) -> dict:
    return await _request("OpenMRS", "POST", f"{_FHIR}/{resource['resourceType']}",
                          json=resource)


async def _find_patient(mrn: str) -> dict | None:
    """Search OpenMRS for the patient holding this MRN. Returns the FHIR Patient or None."""
    # In a FHIR search "A,B" means A or B: escape the separators.
    value = re.sub(r"([\\,|$])", r"\\\1", mrn)
    bundle = await _request("OpenMRS", "GET", f"{_FHIR}/Patient",
                            params={"identifier": value})
    found = {e["resource"]["id"]: e["resource"] for e in bundle.get("entry", [])}
    if len(found) > 1:
        raise ProcessingError("Several OpenMRS patients hold this identifier (PID-3)")
    return next(iter(found.values()), None)


async def _open_visits(patient_uuid: str) -> list[dict]:
    answer = await _request("OpenMRS", "GET", f"{_REST}/visit",
                            params={"patient": patient_uuid, "includeInactive": "false"})
    return answer["results"]


def _now() -> str:
    """To the second: OpenMRS rounds, and a visit cannot end before it starts."""
    return datetime.datetime.now(timezone.utc).isoformat(timespec="seconds")


def _value(parsed: dict, key: str) -> str:
    """Field value. "" (two quotes: delete) counts as empty: nothing is deleted."""
    return "" if parsed[key] == '""' else parsed[key]


def _iso_date(hl7_date: str) -> str:
    """19800101[hhmm…] → 1980-01-01. Partial dates stay partial."""
    digits = hl7_date[:8]
    if not digits.isdigit():
        return hl7_date
    return "-".join(p for p in (digits[:4], digits[4:6], digits[6:]) if p)


async def _register_patient(parsed: dict) -> str:
    """Create the patient in OpenMRS. Returns UUID."""
    firstname = _value(parsed, "firstname")
    if not firstname:
        raise UnusableMessage("OpenMRS needs a first name (PID-5) to register a patient")
    # Every OpenMRS patient needs an "OpenMRS ID" with a check digit. The MRN of
    # the sender is kept next to it, and finds the patient.
    generated = await _request(
        "OpenMRS", "POST",
        f"{_REST}/idgen/identifiersource/{_OPENMRS_ID_GENERATOR}/identifier", json={})
    patient = {
        "resourceType": "Patient",
        "identifier": [
            {"use": "official", "type": {"text": "OpenMRS ID"}, "value": generated["identifier"]},
            {"use": "usual", "type": {"text": "Legacy ID"}, "value": parsed["mrn"]},
        ],
        "name": [{"family": _value(parsed, "lastname"), "given": [firstname]}],
        "gender": _SEX_MAP.get(parsed["sex"].upper(), "unknown"),
    }
    dob = _iso_date(_value(parsed, "birthdate"))
    if dob:
        patient["birthDate"] = dob
    created = await _fhir_post(patient)
    if not created.get("id"):
        raise ProcessingError("OpenMRS returned no patient id")
    return created["id"]


async def _ensure_patient(parsed: dict) -> str:
    """Look up patient in OpenMRS by MRN; register if not found. Returns UUID."""
    existing = await _find_patient(parsed["mrn"])
    return existing["id"] if existing else await _register_patient(parsed)


# ── event handlers ────────────────────────────────────────────────────────────
# A handler may return a note: the message is accepted, but not all of it applied.

async def handle_a01_admit(parsed: dict) -> str | None:
    """ADT^A01 — Admit: ensure patient exists; open a visit unless one is open."""
    patient_uuid = await _ensure_patient(parsed)
    if await _open_visits(patient_uuid):
        return "A visit is already open in OpenMRS: no other one opened"
    await _fhir_post({
        "resourceType": "Encounter",
        "status": "in-progress",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                  "code": "IMP", "display": "inpatient encounter"},
        # This type is what makes OpenMRS open a visit.
        "type": [{"coding": [{"system": "http://fhir.openmrs.org/code-system/visit-type",
                              "code": _FACILITY_VISIT}]}],
        "subject": {"reference": f"Patient/{patient_uuid}"},
        "period": {"start": _now()},
    })


async def handle_a02_transfer(parsed: dict) -> str:
    """ADT^A02 — Transfer: ensure patient exists. The move itself is not recorded."""
    await _ensure_patient(parsed)
    return "Transfer not recorded in OpenMRS: this service keeps no ward"


async def handle_a03_discharge(parsed: dict) -> None:
    """ADT^A03 — Discharge: close the open visit.

    Without one the message is refused (AR): nothing was closed, and a sender
    that repeats it (AE) would end up closing the patient's next stay.
    """
    # A first attempt may have failed, or closed the visit and lost the answer:
    # go on with the visit it had found, not with a later one.
    with get_db() as db:
        visit = db.execute("SELECT ref_id FROM messages WHERE id=?",
                           (parsed["_msg_id"],)).fetchone()["ref_id"]
    if visit:
        if (await _request("OpenMRS", "GET", f"{_REST}/visit/{visit}")).get("stopDatetime"):
            return
    else:
        patient = await _find_patient(parsed["mrn"])
        visits = await _open_visits(patient["id"]) if patient else []
        if not visits:
            raise UnusableMessage("No open visit in OpenMRS for this patient: nothing closed")
        if len(visits) > 1:
            raise UnusableMessage("Several open visits in OpenMRS: close the right one there")
        visit = visits[0]["uuid"]
        with get_db() as db:
            db.execute("UPDATE messages SET ref_id=? WHERE id=?", (visit, parsed["_msg_id"]))
    await _request("OpenMRS", "POST", f"{_REST}/visit/{visit}", json={"stopDatetime": _now()})


async def handle_a04_register(parsed: dict):
    """ADT^A04 — Register: create patient in OpenMRS if not present."""
    await _ensure_patient(parsed)


async def handle_a08_update(parsed: dict) -> str | None:
    """ADT^A08 — Update: name, birth date and sex; register if not found.

    An empty field means "no change". REST rather than FHIR: only the fields
    sent are touched, while FHIR writes the whole patient again.
    """
    patient = await _find_patient(parsed["mrn"])
    if not patient:
        await _register_patient(parsed)
        return None

    change: dict = {}
    name = {"familyName": _value(parsed, "lastname"), "givenName": _value(parsed, "firstname")}
    name = {k: v for k, v in name.items() if v}
    if name:
        change["names"] = [{"uuid": patient["name"][0]["id"], **name}]
    dob = _iso_date(_value(parsed, "birthdate"))
    # A year alone does not replace a full date of that year.
    if dob and not patient.get("birthDate", "").startswith(dob):
        change["birthdate"] = f"{dob}-01-01"[:10]
        change["birthdateEstimated"] = len(dob) < 10
    sex = parsed["sex"].upper()
    if sex in _SEX_MAP:
        change["gender"] = sex
    if change:
        await _request("OpenMRS", "POST", f"{_REST}/person/{patient['id']}", json=change)

    not_applied = []
    if '""' in (parsed["lastname"], parsed["firstname"]):
        not_applied.append("PID-5")
    if parsed["birthdate"] == '""':
        not_applied.append("PID-7")
    if sex and sex not in _SEX_MAP:
        not_applied.append("PID-8")
    if not_applied:
        return f"Deletion or unknown code not applied: {', '.join(not_applied)}"
    return None


async def _find_master_id(mrn: str) -> str | None:
    """Search the MPI for the active patient holding this MRN. Returns its id or None."""
    bundle = await _request("MPI", "GET", f"{MPI_BASE_URL}/fhir/Patient",
                            params={"identifier": mrn})
    entries = bundle.get("entry", [])
    return entries[0]["resource"]["id"] if entries else None


async def _merge_in_mpi(surviving_mrn: str, deprecated_mrn: str, msg_id: int) -> None:
    """Merge the retired patient into the surviving one, unless already done."""
    survivor = await _find_master_id(surviving_mrn)
    if not survivor:
        raise ProcessingError("Surviving patient (PID-3) not found in the MPI")

    retired = await _find_master_id(deprecated_mrn)
    if not retired:
        # Once merged, a patient is no longer found by MRN. If an earlier attempt
        # at this message had found it, its id tells whether the merge is done
        # (answer lost, or merged by an administrator since).
        with get_db() as db:
            known = db.execute("SELECT ref_id FROM messages WHERE id=?", (msg_id,)).fetchone()
        if known["ref_id"]:
            patient = await _request("MPI", "GET", f"{MPI_BASE_URL}/api/patients/{known['ref_id']}")
            if patient.get("merged_into") == survivor:
                return
        raise ProcessingError("Retired patient (MRG-1) not found in the MPI")

    with get_db() as db:
        db.execute("UPDATE messages SET ref_id=? WHERE id=?", (retired, msg_id))
    try:
        await _request("MPI", "POST", f"{MPI_BASE_URL}/api/patients/{survivor}/merge",
                       json={"merge_id": retired})
    except ProcessingError as e:
        if e.http_status == 403:
            raise ProcessingError("Merge refused by the MPI: needs an administrator", 403) from e
        raise


async def _merge_in_openmrs(surviving_mrn: str, deprecated_mrn: str) -> None:
    surviving = await _find_patient(surviving_mrn)
    deprecated = await _find_patient(deprecated_mrn)
    if not surviving or not deprecated:
        raise ProcessingError("patient not found in OpenMRS")
    await _request("OpenMRS", "POST", f"{_FHIR}/Patient/$merge", json={
        "resourceType": "Parameters",
        "parameter": [
            {"name": "source-patient",
             "valueReference": {"reference": f"Patient/{deprecated['id']}"}},
            {"name": "target-patient",
             "valueReference": {"reference": f"Patient/{surviving['id']}"}},
        ],
    })


async def handle_a40_merge(parsed: dict) -> str | None:
    """ADT^A40 — Merge: merge in the MPI, then OpenMRS, publish bus event.

    Returns a note when OpenMRS did not follow the MPI.
    """
    surviving_mrn = parsed["mrn"]
    deprecated_mrn = parsed.get("mrg_mrn")
    if not deprecated_mrn or parsed["_segments"].count("MRG") > 1:
        raise UnusableMessage("A merge needs exactly one retired patient (MRG-1)")

    # 1. Merge in the MPI (admin only today: refused for the hl7 service account)
    await _merge_in_mpi(surviving_mrn, deprecated_mrn, parsed["_msg_id"])

    # 2. FHIR $merge on OpenMRS. The MPI owns identity: once it has merged, the
    #    message is handled, and what OpenMRS answered is kept on the stored row.
    note = None
    try:
        await _merge_in_openmrs(surviving_mrn, deprecated_mrn)
    except ProcessingError as e:
        note = f"Merged in the MPI but not in OpenMRS: {e}"
        log.warning(note)

    # 3. Publish bus event
    await _bus_publish("patient.merged", {
        "surviving_mrn": surviving_mrn,
        "deprecated_mrn": deprecated_mrn,
        "ts": datetime.datetime.now(timezone.utc).isoformat(),
    })
    return note


async def handle_oru_r01(parsed: dict):
    """ORU^R01 — Observation Result: publish every observation on the bus.

    Writing them to a clinical system is the integration hub's job (adapter
    rule). ``message_id`` stays the same when the event is published again.
    """
    await _bus_publish("observation.received", {
        "message_id":  parsed["_msg_id"],
        "control_id":  parsed["control_id"],
        "sending_app": parsed["sending_app"],
        "mrn":         parsed["mrn"],
        "lastname":    parsed["lastname"],
        "firstname":   parsed["firstname"],
        "birthdate":   _iso_date(parsed["birthdate"]),
        "sex":         _SEX_MAP.get(parsed["sex"].upper(), "unknown"),
        "orders":      parsed["orders"],
    })


_HANDLERS = {
    "ADT^A01": handle_a01_admit,
    "ADT^A02": handle_a02_transfer,
    "ADT^A03": handle_a03_discharge,
    "ADT^A04": handle_a04_register,
    "ADT^A08": handle_a08_update,
    "ADT^A40": handle_a40_merge,
    "ORU^R01": handle_oru_r01,
}


# ── store, handle, acknowledge ────────────────────────────────────────────────

# One lock per MSH-10 being handled: a sender that times out may send its message
# again while the first copy is still in progress.
_in_progress: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def _same_message(raw: str, other: str) -> bool:
    """Same content, MSH-7 aside: some senders stamp it again when they resend."""
    a, b = raw.split("|"), other.split("|")
    return a[:6] + a[7:] == b[:6] + b[7:]


def _store_inbound(raw: str, parsed: dict) -> tuple[int, bool]:
    """Store the message, or find it if already received. → (row id, already handled)

    Senders reuse MSH-10 (counter reset), so the content is compared too.
    """
    control_id = parsed.get("control_id")
    with get_db() as db:
        if control_id:
            for row in db.execute(
                "SELECT id,status,raw FROM messages "
                "WHERE direction='inbound' AND control_id=? ORDER BY id DESC",
                (control_id,),
            ):
                if _same_message(row["raw"], raw):
                    return row["id"], row["status"] == "processed"
        cur = db.execute(
            "INSERT INTO messages"
            "(direction,msg_type,control_id,sending_app,patient_id,patient_name,raw) "
            "VALUES('inbound',?,?,?,?,?,?)",
            (parsed.get("msg_type") or "UNKNOWN", control_id, parsed.get("sending_app"),
             parsed.get("mrn"), parsed.get("patient_name"), raw),
        )
        return cur.lastrowid, False


def _update_status(msg_id: int, status: str, error: str = None):
    try:
        with get_db() as db:
            db.execute("UPDATE messages SET status=?, error_msg=? WHERE id=?",
                       (status, error, msg_id))
    except Exception as e:
        log.warning(f"Status update failed for msg {msg_id}: {e}")


async def _handle(parsed: dict, unreadable: str | None) -> tuple[str, str | None]:
    """Run the handler. → (ACK code, reason of a failure or note on a success)"""
    if unreadable:
        return "AR", unreadable
    msg_type = parsed.get("msg_type")
    segments = parsed.get("_segments", [])
    if "MSH" not in segments:
        return "AE", "No MSH segment: not a valid HL7 message"
    try:
        handler = _HANDLERS.get(msg_type)
        if not handler:
            raise UnusableMessage(f"Unsupported message type {msg_type or '(MSH-9 empty)'}")
        if segments.count("MSH") > 1 or segments.count("PID") > 1:
            raise UnusableMessage("Several messages or patients in one: send them one by one")
        if not _value(parsed, "mrn"):
            raise UnusableMessage("No patient identifier (PID-3)")
        return "AA", await handler(parsed)
    except UnusableMessage as e:
        return "AR", str(e)
    except ProcessingError as e:
        return "AE", str(e)
    except Exception as e:
        log.exception("Handler error for %s", msg_type)
        return "AE", f"Internal error ({type(e).__name__})"


async def receive(raw: str, unreadable: str | None = None) -> Receipt:
    """Store an inbound message, handle it, and build its ACK.

    A message sent again keeps its row: it is only acknowledged if it was
    already handled, and handled again otherwise. ``unreadable`` is the reason
    why the text cannot be trusted: the message is then stored and refused.
    """
    try:
        parsed = hl7_parse(raw)
    except Exception as e:
        log.warning("Unreadable HL7 message: %s", type(e).__name__)
        parsed = {}
    msg_type   = parsed.get("msg_type") or "UNKNOWN"
    control_id = parsed.get("control_id", "")

    def ack(code: str, text: str) -> str:
        return build_ack(control_id, code, text, charset=parsed.get("charset", ""))

    lock = _in_progress.setdefault(control_id, asyncio.Lock())
    async with lock:
        try:
            msg_id, handled = _store_inbound(raw, parsed)
        except (sqlite3.Error, OSError) as e:
            log.error("Inbound message could not be stored: %s", e)
            return Receipt(None, msg_type, "AE", ack("AE", "Message could not be stored"))
        if handled:
            log.info("Message %s received again, already handled", msg_id)
            code, detail = "AA", None
        else:
            code, detail = await _handle({**parsed, "_msg_id": msg_id}, unreadable)
            _update_status(msg_id, "processed" if code == "AA" else "error", detail)

    if code != "AA":
        log.error("Inbound message %s (%s) answered %s: %s", msg_id, msg_type, code, detail)
    text = detail or f"{msg_type} accepted"
    return Receipt(msg_id, msg_type, code, ack(code, text))


async def dispatch(raw: str, unreadable: str | None = None) -> str:
    """MLLP entry point: message in, ACK out."""
    return (await receive(raw, unreadable)).ack
