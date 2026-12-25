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
_HDR    = {"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"}
TIMEOUT = httpx.Timeout(8.0)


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


async def _find_patient_uuid(mrn: str) -> str | None:
    """Search OpenMRS FHIR for patient by MRN. Returns UUID or None."""
    bundle = await _request("OpenMRS", "GET", f"{_FHIR}/Patient",
                            params={"identifier": mrn, "_count": "1"})
    entries = bundle.get("entry", [])
    return entries[0]["resource"]["id"] if entries else None


def _iso_date(hl7_date: str) -> str:
    """19800101[hhmm…] → 1980-01-01. Partial dates stay partial."""
    digits = hl7_date[:8]
    if not digits.isdigit():
        return hl7_date
    return "-".join(p for p in (digits[:4], digits[4:6], digits[6:]) if p)


async def _ensure_patient(parsed: dict) -> str:
    """Look up patient in OpenMRS by MRN; create via FHIR if not found. Returns UUID."""
    mrn = parsed["mrn"]
    existing = await _find_patient_uuid(mrn)
    if existing:
        return existing

    # Build FHIR Patient and POST to OpenMRS
    dob = _iso_date(parsed.get("birthdate", ""))
    sex = _SEX_MAP.get((parsed.get("sex") or "U").upper(), "unknown")
    patient = {
        "resourceType": "Patient",
        "identifier": [{"system": "http://openhis.local/mrn", "value": mrn}],
        "name": [{"family": parsed.get("lastname", ""), "given": [parsed.get("firstname", "")]}],
        "gender": sex,
    }
    if dob:
        patient["birthDate"] = dob
    created = await _fhir_post(patient)
    if not created.get("id"):
        raise ProcessingError("OpenMRS returned no patient id")
    return created["id"]


# ── event handlers ────────────────────────────────────────────────────────────

async def handle_a01_admit(parsed: dict):
    """ADT^A01 — Admit: ensure patient exists; create in-progress Encounter."""
    patient_uuid = await _ensure_patient(parsed)
    await _fhir_post({
        "resourceType": "Encounter",
        "status": "in-progress",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                  "code": "IMP", "display": "inpatient encounter"},
        "subject": {"reference": f"Patient/{patient_uuid}"},
        "period": {"start": datetime.datetime.now(timezone.utc).isoformat()},
    })


async def handle_a02_transfer(parsed: dict):
    """ADT^A02 — Transfer: log event, update patient."""
    await _ensure_patient(parsed)


async def handle_a03_discharge(parsed: dict):
    """ADT^A03 — Discharge: ensure patient exists."""
    await _ensure_patient(parsed)


async def handle_a04_register(parsed: dict):
    """ADT^A04 — Register: create patient in OpenMRS if not present."""
    await _ensure_patient(parsed)


async def handle_a08_update(parsed: dict):
    """ADT^A08 — Update: upsert patient demographics."""
    await _ensure_patient(parsed)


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
    surviving_uuid = await _find_patient_uuid(surviving_mrn)
    deprecated_uuid = await _find_patient_uuid(deprecated_mrn)
    if not surviving_uuid or not deprecated_uuid:
        raise ProcessingError("patient not found in OpenMRS")
    await _request("OpenMRS", "POST", f"{_FHIR}/Patient/$merge", json={
        "resourceType": "Parameters",
        "parameter": [
            {"name": "source-patient",
             "valueReference": {"reference": f"Patient/{deprecated_uuid}"}},
            {"name": "target-patient",
             "valueReference": {"reference": f"Patient/{surviving_uuid}"}},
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
        if not parsed["mrn"]:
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
    text = f"{msg_type} accepted" if code == "AA" else detail
    return Receipt(msg_id, msg_type, code, ack(code, text))


async def dispatch(raw: str, unreadable: str | None = None) -> str:
    """MLLP entry point: message in, ACK out."""
    return (await receive(raw, unreadable)).ack
