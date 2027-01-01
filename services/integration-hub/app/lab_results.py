"""
Results validated in OpenELIS → DiagnosticReport and Observations in OpenMRS.

OpenELIS writes one report per test, and its value in an Observation. The
clinician reads the Observations: a report without them is not in the results
page of OpenMRS. Report and values are read again at each attempt, so a late
retry sends the latest version.

A value that OpenMRS cannot hold does not hold back its report. It is audited and
retried on its own ("lab-values"): the site may have to complete its dictionary.
"""
import time
from datetime import datetime

import httpx
from openhis_sdk.identity import same_person

from app import delivery, filing
from app.concepts import Refused, find_concept
from app.config import is_deployed
from app.db import report_ids
from app.delivery import NotSupported, Route
from app.services import demographics, openelis, openmrs, patient_mrn
from app.translators.observation import plain_number

# OpenELIS writes the sample and its result at the same moment, in any order. Without the
# sample after this time, the result goes without the number of the laboratory.
_SPECIMEN_WAIT_S = 600
_CORRECTING = "the laboratory is correcting this result: it will be sent once validated"


def version_key(observation: dict) -> str:
    """OpenELIS corrects a result by a new version of the same Observation."""
    return f"{observation['id']}/{observation['meta']['versionId']}"


async def _openmrs_patient(dr: dict) -> tuple[dict, bool]:
    """The OpenMRS patient of a report, and whether OpenMRS has merged into this record the
    one that OpenELIS knows. The record that is kept has its hospital number."""
    openmrs_id = await openelis.get_openmrs_id(dr)
    try:
        return await openmrs.get_resource("Patient", openmrs_id), False
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (404, 410):
            raise
        into = await openmrs.merged_into(openmrs_id)
        if into is None:
            raise LookupError("OpenMRS no longer has the patient of this result") from exc
        known = await openelis.get_patient_of(dr)
        kept = await openmrs.find_patient(openelis.patient_number(known))
        # Another number: this one was merged too, or somebody else has the hospital number.
        if not kept or (await openmrs.get_internal_number(kept["id"]) != into
                        and not same_person(demographics(known), demographics(kept))):
            raise LookupError("OpenMRS has merged the patient of this result into another record, "
                              "and it is not certain which one") from exc
        return kept, True


async def _values_after_merge(dr: dict, patient_id: str) -> list[str]:
    """Ids, in the record that was kept, of every value filed for this report: they are new,
    and the report no longer has them."""
    values = []
    for ref in dr.get("result", []):
        prefix = f"oe/{ref['reference'].split('/')[-1]}/"
        for key, filed in (await report_ids.with_prefix(prefix)).items():
            now = await filing.after_merge(filed, patient_id)
            if now != filed:
                await report_ids.put(key, now)
            values.append(now)
    return values


async def _send(dr: dict) -> tuple[str, Exception | None]:
    """File a report with its values, in place of the previous ones. Returns its
    OpenMRS id, and why a value is missing if one is."""
    observations = await openelis.get_observations(dr)
    if any(o["status"] != "final" for o in observations):
        raise NotSupported(_CORRECTING)
    # Read, because OpenMRS accepts a report about a patient it does not have, and
    # files it under nobody.
    patient, merged = await _openmrs_patient(dr)
    subject = {"reference": f"Patient/{patient['id']}"}

    key = f"oe/{dr['id']}"
    known = await report_ids.get(key)
    filed = await openmrs.get_resource("DiagnosticReport", known) if known else {"status": "final"}
    previous = [ref["reference"].split("/")[-1] for ref in filed.get("result", [])]
    if merged:
        previous = await _values_after_merge(dr, patient["id"])

    values, missing = [], None
    try:
        for o in observations:
            values.append(await _file_value(o, subject, "amended" if previous else "final"))
    except (Refused, NotSupported) as exc:
        missing = exc
    replaced = [v for v in previous if v not in values]
    for value in replaced:      # even by nothing: the laboratory no longer says so
        await openmrs.delete_resource("Observation", value)

    # OpenMRS refuses a report based on a request that it does not have, and
    # OpenELIS makes a request of its own for each test.
    report = {**{k: v for k, v in dr.items() if k != "basedOn"}, "subject": subject,
              "status": "amended" if replaced else filed["status"],
              "result": [{"reference": f"Observation/{v}"} for v in values]}
    if not known:
        try:
            known = await filing.lab_report(report)
        except httpx.HTTPStatusError as exc:
            # Often one cause for both: no concept has this code.
            raise RuntimeError("; ".join(filter(None, (
                str(missing or ""), delivery.describe(exc))))) from exc
        await report_ids.put(key, known)
    elif (merged or values != previous) and not await openmrs.update_resource({**report, "id": known}):
        raise LookupError("this report is no longer in OpenMRS")
    return known, missing


async def _read_value(o: dict) -> tuple[str, str]:
    """One result as text, and its unit. Raises Refused when that is not certain."""
    name = o["code"]["coding"][0]["display"]
    if "valueCodeableConcept" in o:
        text, unit = o["valueCodeableConcept"]["coding"][-1]["display"], ""
    elif "valueQuantity" in o:
        text, unit = str(o["valueQuantity"]["value"]), o["valueQuantity"].get("unit", "")
    else:
        text = o.get("valueString", "").strip()
        unit = await openelis.get_unit(o["code"]["coding"][0].get("code"), name)
        if unit is None:
            raise Refused(f"the catalogue of OpenELIS does not give one unit for {name}")
    if not text or not o.get("effectiveDateTime"):
        raise Refused(f"the result of {name} has no {'date' if text else 'value'}")
    return text, unit


async def read_report(report_id: str) -> dict | None:
    """A report for a receiver that has neither OpenELIS nor OpenMRS: who it is
    about, and its results as the laboratory gave them. None if it is gone.

    Raises NotSupported while the laboratory corrects it, Refused or LookupError
    when the patient, a value or a unit is not certain, ValueError when OpenELIS has
    not written all of it yet.
    """
    report = await openelis.get_report(report_id)
    if report is None:
        return None
    observations = sorted(await openelis.get_observations(report), key=lambda o: o["id"])
    if any(o["status"] != "final" for o in observations):
        raise NotSupported(_CORRECTING)
    if not observations:
        raise Refused("this report has no result")

    specimen = await openelis.get_specimen(report)
    if report.get("specimen") and not specimen and time.time() < _SPECIMEN_WAIT_S + \
            datetime.fromisoformat(report["meta"]["lastUpdated"]).timestamp():
        raise ValueError("OpenELIS has not written the specimen of this report yet")
    patient = await openelis.get_patient_of(report)
    if openelis.is_linked(patient) and is_deployed("emr"):
        patient, _ = await _openmrs_patient(report)
        mrn = patient_mrn(patient)
    else:
        mrn = openelis.patient_number(patient)
    if not mrn:
        raise Refused("the patient has no number: a receiver could not tell who it is")

    results = []
    for o in observations:
        coding, (value, unit) = o["code"]["coding"][0], await _read_value(o)
        results.append({"code": coding.get("code"), "name": coding["display"],
                        "value": value, "unit": unit, "date": o["effectiveDateTime"][:10]})
    specimen = specimen or {}
    return {
        "report_id": report_id,
        "version":   ",".join(version_key(o) for o in observations),
        "patient":   {"mrn": mrn, **demographics(patient)},
        "specimen":  {"number": specimen.get("accessionIdentifier", {}).get("value", ""),
                      "type": specimen.get("type", {}).get("coding", [{}])[0].get("display", "")},
        "results":   results,
    }


async def _file_value(o: dict, subject: dict, status: str) -> str:
    """File one result as an Observation, once. Returns its OpenMRS id. Raises
    Refused or NotSupported when OpenMRS cannot hold it as it is."""
    key = f"oe/{version_key(o)}"
    filed = await report_ids.get(key)
    if filed:
        return filed

    code, name = o["code"]["coding"][0].get("code"), o["code"]["coding"][0]["display"]
    if not code:
        raise Refused(f"{name} has no LOINC code in OpenELIS")
    label = f"{code} ({name})"
    if "valueCodeableConcept" in o:
        raise NotSupported(f"the result of {label} is an answer from a list of OpenELIS, "
                           "that OpenMRS does not know")
    text, unit = await _read_value(o)
    number = plain_number(text)
    concept = await find_concept("LOINC", code, label,
                                 ("Text",) if number is None else ("Numeric", "Text"), unit)
    if concept["datatype"]["name"] == "Numeric":
        value = {"valueQuantity": {"value": number, "unit": unit}}
    else:
        # Nothing else says the unit of a text such as "<0.5".
        measured = unit and any(c.isdigit() for c in text)
        value = {"valueString": f"{text} {unit}" if measured else text}
    try:
        filed = await filing.observation({
            "resourceType": "Observation", "status": status,
            # A coding without system is an OpenMRS concept UUID.
            "code": {"coding": [{"code": concept["uuid"]}, *o["code"]["coding"]], "text": name},
            "subject": subject, "effectiveDateTime": o["effectiveDateTime"], **value})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 422:
            raise
        raise Refused(f"OpenMRS refuses the result of {label}: {_reason(exc.response)}") from exc
    await report_ids.put(key, filed)
    return filed


def _reason(refusal: httpx.Response) -> str:
    """What OpenMRS says, such as: the concept does not allow decimals."""
    try:
        return refusal.json()["issue"][0]["diagnostics"].split("reason: ")[-1][:200]
    except (ValueError, LookupError, TypeError):
        return "HTTP 422"


async def _filed(rid: str, dr: dict, sent: tuple[str, Exception | None]) -> None:
    if sent[1]:
        await delivery.deliver("lab-values", rid, dr)


async def _send_values(dr: dict) -> str:
    report_id, missing = await _send(dr)
    if missing:
        raise missing
    return report_id


delivery.ROUTES.update({
    "reports": Route("DiagnosticReport", "oe→omrs", "result_routed", "result_route_failed",
                     _send, _filed),
    "lab-values": Route("DiagnosticReport", "oe→omrs", "value_routed", "value_route_failed",
                        _send_values),
})
