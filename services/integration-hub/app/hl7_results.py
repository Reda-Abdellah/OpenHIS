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

from app import bus, delivery
from app.db import audit, retry_queue
from app.delivery import Route
from app.services import openmrs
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
    results = [
        {"message_id": event["message_id"], "mrn": event["mrn"], "obx": obx,
         "observed_at": obx["observed_at"] or order["observed_at"]}
        for order in event["orders"] for obx in order["observations"]
    ]
    items = {f"{message}/{n}": result for n, result in enumerate(results, 1)}
    if await retry_queue.put_message(message, KIND, items, time.time()):
        await audit.log_event("event_received", "Observation", message, "hl7→hub", "ok",
                              f"{len(items)} results")


async def _push(result: dict) -> str:
    obx = result["obx"]
    patient_uuid = await openmrs.find_patient_uuid(result["mrn"])
    if not patient_uuid:
        raise LookupError("no patient in OpenMRS has the MRN of this result")
    observation = to_fhir_observation_from_hl7(obx, result["observed_at"], patient_uuid)
    code = f"{obx['code']} ({obx['system'] or 'no coding system'})"
    # A coding without system is an OpenMRS concept UUID.
    observation["code"]["coding"].insert(0, {"code": await _find_concept(obx, observation, code)})
    try:
        return await openmrs.post_resource(observation)
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"code {code}: {delivery.describe(exc)}") from exc


async def _find_concept(obx: dict, observation: dict, code: str) -> str:
    """UUID of the one concept of the site's dictionary that can hold this result.

    OpenMRS keeps the number without its unit and shows it with the unit of the
    concept: 79 g/L would become 79 g/dL. It must be refused here.
    """
    source = _CONCEPT_SOURCES.get(obx["system"], obx["system"])
    concepts = await openmrs.find_concepts(source, obx["code"]) if source else []
    if not concepts:
        raise LookupError(f"OpenMRS has no concept for code {code}")
    concepts = [c for c in concepts if _says_no_more(c, obx["code"])]
    if not concepts:
        raise LookupError(f"OpenMRS only has a more specific concept for code {code}")

    datatype = "Numeric" if "valueQuantity" in observation else "Text"
    usable = [c for c in concepts if c["datatype"]["name"] == datatype]
    if not usable:
        known = "/".join(sorted({c["datatype"]["name"] for c in concepts}))
        raise ValueError(f"OpenMRS takes {known} values for code {code}, this result is {datatype}")

    if datatype == "Numeric":
        known = "/".join(c["units"] or "no unit" for c in usable)
        usable = [c for c in usable if _unit(c["units"]) == _unit(obx["unit"])]
        if not usable:
            raise ValueError(f"OpenMRS holds code {code} in {known}, "
                             f"this result is in {obx['unit'] or 'no unit'}")
    if len(usable) > 1:
        raise LookupError(f"{len(usable)} OpenMRS concepts match code {code}")
    return usable[0]["uuid"]


def _says_no_more(concept: dict, code: str) -> bool:
    """False if the concept is narrower than the code: the record would then say
    more than the laboratory did."""
    return any(m["conceptMapType"]["name"] in ("SAME-AS", "BROADER-THAN")
               for m in concept["mappings"] if m["conceptReferenceTerm"]["code"] == code)


def _unit(text: str | None) -> str:
    """Hide spelling differences only: l or L, 10*3 or 10^3, µ or u. Case matters
    elsewhere (G/L is not g/L)."""
    return (text or "").replace(" ", "").translate(str.maketrans("l*µμ", "L^uu"))


async def _filed(_id: str, result: dict, omrs_id: str) -> None:
    await bus.publish("observation.synced", {
        "message_id": result["message_id"],
        "omrs_id": omrs_id,
    })


delivery.ROUTES[KIND] = Route(
    "Observation", "hub→omrs", "fhir_pushed", "fhir_push_failed", _push, _filed)
