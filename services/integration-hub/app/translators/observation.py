import datetime, json, re
from urllib.parse import quote

def to_fhir_observations_from_ai(job: dict) -> list:
    """Convert AI controller job result_summary → list of FHIR Observations."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    summary = job.get("result_summary")
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except Exception:
            return []
    if not summary:
        return []
    observations = []
    for i, finding in enumerate(summary.get("findings", [])):
        observations.append({
            "resourceType": "Observation",
            "id": f"ai-{job['id'][:8]}-{i}",
            "status": "preliminary",
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                       "code": "imaging"}]}],
            "code": {"text": f"AI Finding: {finding.get('type', 'finding')}"},
            "subject": {"reference": f"Patient/{job.get('patient_id', 'unknown')}"},
            "issued": now,
            "valueString": finding.get("description"),
            "interpretation": [{"text": finding.get("severity", "unknown")}],
            "bodySite": {"text": finding.get("location")},
            "note": [{"text": f"Pipeline: {job.get('pipeline_id')} | Modality: {job.get('modality')}"}],
        })
    return observations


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
        moment = datetime.datetime.strptime(date + (time or "").ljust(6, "0") + (offset or ""),
                                            "%Y%m%d%H%M%S" + ("%z" if offset else ""))
    except (AttributeError, ValueError):
        raise ValueError("no valid observation date in OBX-14 or OBR-7") from None
    if not time:
        return moment.date().isoformat()
    return (moment if offset else moment.astimezone()).isoformat()
