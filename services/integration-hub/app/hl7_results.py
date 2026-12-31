"""
Results received by the hl7 service (ORU^R01) → FHIR Observations in OpenMRS.

An ``observation.received`` event is stored whole before it is acknowledged on
the bus. The next poll cycle sends its results one by one (app.delivery): one
that OpenMRS refuses is audited and retried alone.
"""
import hashlib
import json
import time

import httpx
from openhis_sdk.identity import same_person

from app import bus, delivery, filing
from app.concepts import find_concept
from app.db import audit, report_ids, retry_queue
from app.delivery import Route
from app.services import demographics, openmrs
from app.translators.observation import to_fhir_observation_from_hl7

KIND = "hl7-result"

# HL7 coding system ids whose concept source has another name in OpenMRS.
_CONCEPT_SOURCES = {"LN": "LOINC"}


async def take_in(event: dict) -> None:
    """Bus handler: store the results of a message, once."""
    # message_id restarts at 1 if the hl7 database is lost. The content tells a
    # repeated event from another message that has the same number.
    digest = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()[:12]
    message = f"{event['message_id']}-{digest}"
    who = {k: event.get(k) for k in ("firstname", "lastname", "birthdate")}
    results = [
        {"message_id": event["message_id"], "mrn": event["mrn"], "patient": who, "obx": obx,
         "observed_at": obx["observed_at"] or order["observed_at"]}
        for order in event["orders"] for obx in order["observations"]
    ]
    items = {f"{message}/{n}": {**result, "id": f"{message}/{n}"}
             for n, result in enumerate(results, 1)}
    if await retry_queue.put_message(message, KIND, items, time.time()):
        await audit.log_event("event_received", "Observation", message, "hl7→hub", "ok",
                              f"{len(items)} results"
                              + (f"; not in OpenMRS: {event['left_out']}" if event.get("left_out") else ""))


async def _push(result: dict) -> str:
    obx = result["obx"]
    patient = await openmrs.find_patient(result["mrn"])
    if not patient:
        raise LookupError("no patient in OpenMRS has the MRN of this result")
    if same_person(result.get("patient", {}), demographics(patient)) is False:
        raise LookupError("in OpenMRS, the MRN of this result is the one of another patient: "
                          "neither the name nor the birth date is the same")
    observation = to_fhir_observation_from_hl7(obx, result["observed_at"], patient["id"])
    code = f"{obx['code']} ({obx['system'] or 'no coding system'})"
    concept = await find_concept(
        _CONCEPT_SOURCES.get(obx["system"], obx["system"]), obx["code"], code,
        ("Numeric" if "valueQuantity" in observation else "Text",), obx["unit"])
    # A coding without system is an OpenMRS concept UUID.
    observation["code"]["coding"].insert(0, {"code": concept["uuid"]})
    try:
        filed = await filing.observation(observation)
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"code {code}: {delivery.describe(exc)}") from exc
    if "id" in result:      # not in what version 0.7 left in the queue
        await report_ids.put(f"hl7/{result['id']}", filed)
    return filed


async def _filed(_id: str, result: dict, omrs_id: str) -> None:
    await bus.publish("observation.synced", {
        "message_id": result["message_id"],
        "omrs_id": omrs_id,
    })


delivery.ROUTES[KIND] = Route(
    "Observation", "hub→omrs", "fhir_pushed", "fhir_push_failed", _push, _filed)
