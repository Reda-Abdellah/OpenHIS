"""
Results validated in OpenELIS → DiagnosticReport and Observations in OpenMRS.

OpenELIS writes one report per test, and its value in an Observation. The
clinician reads the Observations: a report without them is not in the results
page of OpenMRS. Report and values are read again at each attempt, so a late
retry sends the latest version.

A value that OpenMRS cannot hold does not hold back its report. It is audited and
retried on its own ("lab-values"): the site may have to complete its dictionary.
"""
import httpx

from app import bus, delivery
from app.concepts import Refused, find_concept
from app.db import report_ids
from app.delivery import NotSupported, Route
from app.services import openelis, openmrs
from app.translators.observation import plain_number


def version_key(observation: dict) -> str:
    """OpenELIS corrects a result by a new version of the same Observation."""
    return f"{observation['id']}/{observation['meta']['versionId']}"


async def _send(dr: dict) -> tuple[str, Exception | None]:
    """File a report with its values, in place of the previous ones. Returns its
    OpenMRS id, and why a value is missing if one is."""
    observations = await openelis.get_observations(dr)
    if any(o["status"] != "final" for o in observations):
        raise NotSupported("the laboratory is correcting this result: "
                           "it will be sent once validated")
    openmrs_id = await openelis.get_openmrs_id(dr)
    # OpenMRS accepts a report about a patient it does not have, and files it
    # under nobody.
    await openmrs.get_resource("Patient", openmrs_id)
    subject = {"reference": f"Patient/{openmrs_id}"}

    key = f"oe/{dr['id']}"
    known = await report_ids.get(key)
    filed = await openmrs.get_resource("DiagnosticReport", known) if known else {"status": "final"}
    previous = [ref["reference"].split("/")[-1] for ref in filed.get("result", [])]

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
            known = await openmrs.post_resource(report)
        except httpx.HTTPStatusError as exc:
            # Often one cause for both: no concept has this code.
            raise RuntimeError("; ".join(filter(None, (
                str(missing or ""), delivery.describe(exc))))) from exc
        await report_ids.put(key, known)
    elif values != previous and not await openmrs.update_resource({**report, "id": known}):
        raise LookupError("this report is no longer in OpenMRS")
    return known, missing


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
    if "valueQuantity" in o:
        text, unit = str(o["valueQuantity"]["value"]), o["valueQuantity"].get("unit")
    else:
        text, unit = o.get("valueString", "").strip(), await openelis.get_unit(code, name)
        if unit is None:
            raise Refused(f"the catalogue of OpenELIS does not give one unit for {label}")
    if not text or not o.get("effectiveDateTime"):
        raise Refused(f"the result of {label} has no {'date' if text else 'value'}")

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
        filed = await openmrs.post_resource({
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
    await bus.publish("lab_result.ready", {
        "oe_id": rid,
        "subject": dr.get("subject", {}).get("reference"),
    })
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
