"""Hub bus consumer — closes the DEF-010 loop.

Subscribes to ``patient.synced``. When the event originates from the MPI
REST plane (payload ``source == "mpi"``), the patient exists only in the
MPI: the OpenMRS poll loop never sees it, so it would never reach
OpenELIS. This consumer resolves the master record + cross-references
from the MPI and upserts a FHIR Patient into OpenELIS through the
existing adapter. ``app.delivery`` audits it, and retries it.

Events published by the hub's own poll loop carry ``source ==
"integration-hub"`` (or no source) and are ignored — the poll path
already synced those patients.

``observation.received`` (HL7 results) is handled by ``app.hl7_results``,
``identity.user-disabled`` by ``app.user_sessions``.

Consumer group: integration-hub
Consumer name:  hub-1
"""
import logging
import os

import httpx
import redis.asyncio as aioredis

from app import delivery, hl7_results, user_sessions
from app.config import is_deployed
from app.delivery import Route
from app.services import MRN_SYSTEM, openelis
from app.token import get_service_token
from openhis_sdk.bus import BusConsumer

log = logging.getLogger("hub.bus_consumer")

GROUP    = "integration-hub"
CONSUMER = "hub-1"

REDIS_URL = os.environ.get("REDIS_URL", "")
MPI_URL   = os.environ.get("MPI_URL", "http://mpi:8007")

# master_id → oe_id mapping. OpenELIS re-keys identifiers in its FHIR
# projection (pat_guid/pat_uuid), so the adapter's search-by-external-
# identifier can never find a previously pushed patient — without this
# map every re-emitted patient.synced would create a duplicate.
_MAP_KEY = "openhis:hub:mpi_oe_map"
_map_client: aioredis.Redis | None = None


def _get_map_client() -> aioredis.Redis | None:
    global _map_client
    if not REDIS_URL:
        return None
    if _map_client is None:
        _map_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _map_client


async def _get_mapped_oe_id(master_id: str) -> str | None:
    """Fail-soft read — a Redis hiccup must not block the sync."""
    client = _get_map_client()
    if client is None:
        return None
    try:
        return await client.hget(_MAP_KEY, master_id)
    except Exception as exc:
        log.warning("mpi→oe map read failed: %s", exc)
        return None


async def _store_mapping(master_id: str, oe_id: str) -> None:
    client = _get_map_client()
    if client is None:
        return
    try:
        await client.hset(_MAP_KEY, master_id, oe_id)
    except Exception as exc:
        log.warning("mpi→oe map write failed: %s", exc)

_SEX_TO_FHIR = {"male": "male", "female": "female", "m": "male", "f": "female"}


async def _mpi_get(path: str) -> dict | list | None:
    """Authenticated MPI read (hub SA carries internal-sync). None on failure."""
    try:
        token = await get_service_token()
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"{MPI_URL}{path}",
                            headers={"Authorization": f"Bearer {token}"})
            if r.status_code != 200:
                log.warning("MPI GET %s returned %s", path, r.status_code)
                return None
            return r.json()
    except httpx.HTTPError as exc:
        log.warning("MPI GET %s failed: %s", path, exc)
        return None


def _to_fhir_patient(master: dict, xrefs: list[dict]) -> dict:
    """Map an MPI master record + cross-references to a FHIR R4 Patient."""
    identifiers = [{"system": MRN_SYSTEM, "value": master.get("mrn", "")}]
    for x in xrefs:
        if x.get("system_id"):
            identifiers.append({
                "system": f"urn:openhis:{x.get('system', 'unknown')}",
                "value":  x["system_id"],
            })
    patient: dict = {
        "resourceType": "Patient",
        "identifier":   identifiers,
        "name": [{
            "family": master.get("lastname", ""),
            "given":  [master.get("firstname", "")],
        }],
        "active": master.get("status", "active") == "active",
    }
    sex = _SEX_TO_FHIR.get((master.get("sex") or "").lower())
    if sex:
        patient["gender"] = sex
    if master.get("birthdate"):
        patient["birthDate"] = master["birthdate"]
    return patient


async def _handle_patient_synced(payload: dict) -> None:
    """MPI-originated patient.synced → upsert the patient into OpenELIS. From
    there on app.delivery owes it: an outage of OpenELIS may last for hours."""
    if payload.get("source") != "mpi":
        return  # poll-loop patients are already synced by the worker

    master_id = payload.get("master_id")
    if not master_id:
        log.warning("patient.synced from mpi without master_id: %s", payload)
        return
    await delivery.deliver(KIND, master_id, {"master_id": master_id})


async def _send_to_openelis(item: dict) -> str:
    master_id = item["master_id"]
    master = await _mpi_get(f"/api/patients/{master_id}")
    xrefs = await _mpi_get(f"/api/crossref?master_id={master_id}")
    if not isinstance(master, dict) or not isinstance(xrefs, list):
        raise RuntimeError(f"MPI record {master_id} unavailable")
    patient = _to_fhir_patient(master, xrefs)
    # OpenELIS re-keys the identifiers: without the map, a patient that it already
    # has would be created again.
    if already := await _get_mapped_oe_id(master_id):
        # The worker corrects the patients of OpenMRS, from OpenMRS.
        if patient["active"] and not any(x.get("system") == "openmrs" for x in xrefs):
            await openelis.correct_patient(already, patient)
        return already
    return await openelis.upsert_patient(patient)


async def _sent(master_id: str, _item: dict, oe_id: str) -> None:
    await _store_mapping(master_id, oe_id)
    log.info("MPI patient %s is %s in OpenELIS", master_id, oe_id)


_CHECKED = "openhis:hub:mpi_oe_checked"


async def check_known_patients() -> None:
    """Once for each patient sent before version 0.8: OpenELIS exchanged the day and the
    month of the birth dates (DEF-114)."""
    client = _get_map_client()
    if client is None or not is_deployed("laboratory"):
        return
    try:
        for master_id in await client.hkeys(_MAP_KEY):
            if not await client.sismember(_CHECKED, master_id):
                await delivery.deliver(KIND, master_id, {"master_id": master_id})
                await client.sadd(_CHECKED, master_id)
    except Exception as exc:
        log.error("Check of the patients of the MPI stopped, the next start will go on: %s", exc)


KIND = "mpi-patients"
delivery.ROUTES[KIND] = Route("Patient", "mpi→oe", "patient_synced", "patient_sync_failed",
                              _send_to_openelis, _sent)


_HANDLERS = {
    "patient.synced": _handle_patient_synced,
    "observation.received": hl7_results.take_in,
    "identity.user-disabled": user_sessions.close_all,
}


async def consume_loop() -> None:
    """Main consumer loop — runs until the task is cancelled."""
    consumer = BusConsumer(
        redis_url=REDIS_URL,
        group=GROUP,
        consumer=CONSUMER,
        handlers=_HANDLERS,
    )
    await consumer.run()
