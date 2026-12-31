import datetime, re
from urllib.parse import quote

from app.translators.diagnostic_report import RADIOLOGY_RESULTS


def to_fhir_observation_from_ai(job: dict, patient_fhir_id: str) -> dict:
    """Convert a job of the AI controller → FHIR Observation.

    One text, whose first line says what it is: not every screen shows the status.
    Raises ValueError when the pipeline gave neither an impression nor a finding.
    """
    summary = job["result_summary"]
    content = [summary["impression"]] if summary["impression"] else []
    content += [_finding(f) for f in summary["findings"]]
    if not content:
        raise ValueError("the pipeline gave neither an impression nor a finding")
    return {
        "resourceType": "Observation",
        "status": "preliminary",
        "code": {"coding": [RADIOLOGY_RESULTS], "text": "AI result"},
        "subject": {"reference": f"Patient/{patient_fhir_id}"},
        "effectiveDateTime": job["finished_at"],
        "valueString": "\n".join([
            "AI RESULT - NOT REVIEWED BY A RADIOLOGIST",
            f"Pipeline: {job['pipeline_name']} {summary['pipeline_version']}",
            f"Images: {job['modality']} {job['body_part']}, study {job['study_uid']}",
            "", *content]),
    }


def _finding(finding: dict | str) -> str:
    if isinstance(finding, str):
        return f"- {finding}"
    details = [finding[k] for k in ("location", "severity") if finding.get(k)]
    if finding.get("confidence") is not None:
        details.append(f"confidence {finding['confidence']:.0%}")
    name = finding.get("description") or finding.get("type")
    return f"- {name} ({', '.join(details)})" if details else f"- {name}"


# HL7 table 0085. OpenMRS only knows preliminary, final and amended, and stores
# any other status as "final": a correction is sent as "amended", which FHIR
# defines as the parent of "corrected", and the rest is refused here.
_OBX_STATUS_TO_FHIR = {
    "F": "final",
    "C": "amended",
    "P": "preliminary",
    "R": "preliminary",     # entered, not verified
    "S": "preliminary",     # partial
}
# Codes of HL7 table 0078 that FHIR kept as they are.
_FLAGS = {"N", "A", "AA", "H", "HH", "L", "LL", "<", ">", "U", "D", "B", "W",
          "S", "R", "I", "MS", "VS", "POS", "NEG"}
_NUMBER = r"([+-]?(?:\d+\.?\d*|\.\d+))"
_PLAIN_NUMBER = {
    "NM": re.compile(_NUMBER, re.ASCII),
    "SN": re.compile(rf"(?:=?\^)?{_NUMBER}\^*", re.ASCII),    # comparator^number^separator^number
}
_TIMESTAMP = re.compile(r"(\d{8})(?:(\d\d(?:\d\d){0,2})(?:\.\d+)?([+-]\d{4})?)?", re.ASCII)


def to_fhir_observation_from_hl7(obx: dict, observed_at: str, patient_fhir_id: str) -> dict:
    """Convert one OBX of an observation.received event → FHIR Observation.

    Raises ValueError when it is not a result, or lacks what makes it one.
    """
    status = _OBX_STATUS_TO_FHIR.get(obx["status"])
    if not status:
        detail = f"OBX-11 is '{obx['status']}': not a result to file"
        if obx["status"] in ("D", "W"):
            detail += ". Withdrawn by the laboratory: a copy already in OpenMRS must be voided there"
        raise ValueError(detail)
    if not obx["value"]:
        raise ValueError("OBX-5 is empty: no value to file")

    name = obx["name"] or obx["code"]
    observation = {
        "resourceType": "Observation",
        "status": status,
        "code": {"coding": [{"system": _coding_system(obx["system"]), "code": obx["code"],
                             "display": name}],
                 "text": name},
        "subject": {"reference": f"Patient/{patient_fhir_id}"},
        "effectiveDateTime": _fhir_datetime(observed_at),
    }
    pattern = _PLAIN_NUMBER.get(obx["value_type"])
    number = pattern.fullmatch(obx["value"].strip()) if pattern else None
    if number:
        observation["valueQuantity"] = {"value": _to_number(number[1])}
        if obx["unit"]:
            observation["valueQuantity"]["unit"] = obx["unit"]
    elif obx["value_type"] == "SN":
        observation["valueString"] = obx["value"].replace("^", "")      # <^10 → <10
    else:
        observation["valueString"] = obx["value"]

    flags = [f.split("^")[0] for f in obx["abnormal_flag"].split("~") if f]
    if flags:
        observation["interpretation"] = [_interpretation(f) for f in flags]
    if obx["reference_range"]:
        observation["referenceRange"] = [{"text": obx["reference_range"]}]
    return observation


def _to_number(digits: str) -> float | int:
    return float(digits) if "." in digits else int(digits)


def plain_number(text: str) -> float | int | None:
    """The number that a result kept as text is. None for <10, 7,9 or a word."""
    found = _PLAIN_NUMBER["NM"].fullmatch(text)
    return _to_number(found[1]) if found else None


def _coding_system(hl7_id: str) -> str:
    return "http://loinc.org" if hl7_id == "LN" else f"urn:openhis:hl7:{quote(hl7_id, safe='')}"


def _interpretation(flag: str) -> dict:
    if flag not in _FLAGS:
        return {"text": flag}
    return {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                        "code": flag}],
            "text": flag}


def _fhir_datetime(hl7_timestamp: str) -> str:
    """20261225[hhmm[ss]][+zzzz] → FHIR. Without an offset, the time is taken as
    local to the hub (TZ of its container, UTC by default)."""
    parts = _TIMESTAMP.fullmatch(hl7_timestamp.split("^")[0])
    try:
        date, time, offset = parts.groups()
        moment = datetime.datetime.strptime(  # noqa: DTZ007 — see the last line
            date + (time or "").ljust(6, "0") + (offset or ""),
            "%Y%m%d%H%M%S" + ("%z" if offset else ""))
    except (AttributeError, ValueError):
        raise ValueError("no valid observation date in OBX-14 or OBR-7") from None
    if not time:
        return moment.date().isoformat()
    return (moment if offset else moment.astimezone()).isoformat()
