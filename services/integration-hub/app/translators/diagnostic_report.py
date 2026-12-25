import datetime

def to_fhir_diagnostic_report_lab(payload: dict) -> dict:
    """Convert LIS final result payload → FHIR DiagnosticReport."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    observations = []
    for i, r in enumerate(payload.get("results", [])):
        observations.append({
            "resourceType": "Observation",
            "id": f"obs-{payload.get('order_id')}-{i}",
            "status": "final",
            "code": {"text": r.get("analyte")},
            "subject": {"reference": f"Patient/{payload.get('ehr_patient_id')}"},
            "valueQuantity": {
                "value": _try_float(r.get("value")),
                "unit":  r.get("unit", ""),
                "system": "http://unitsofmeasure.org",
            },
            "interpretation": [{"text": r.get("flag", "normal")}],
            "referenceRange": [{"text": r.get("reference_range")}] if r.get("reference_range") else [],
        })
    return {
        "resourceType": "DiagnosticReport",
        "id": f"lab-{payload.get('order_id')}",
        "status": "final",
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0074",
                                   "code": "LAB", "display": "Laboratory"}]}],
        "code": {"text": payload.get("test_code", "Lab Result")},
        "subject": {"reference": f"Patient/{payload.get('ehr_patient_id')}"},
        "issued": now,
        "result": [{"reference": f"#{o['id']}"} for o in observations],
        "contained": observations,
    }

# "amended" rather than its narrower "appended": OpenMRS does not know the
# latter and would store "unknown".
_RIS_STATUS_TO_FHIR = {"FINAL": "final", "ADDENDUM": "amended"}

# UUID of the CIEL concept "Radiology results" (datatype Text). OpenMRS refuses a
# report without a concept of its dictionary; without a system, it reads the code
# as a concept UUID.
_RADIOLOGY_RESULTS = {"code": "1392AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}


def to_fhir_diagnostic_report_radiology(report: dict, patient_fhir_id: str) -> dict:
    """Convert a RIS report (JSON of its GET /api/reports/*) → FHIR DiagnosticReport."""
    status = _RIS_STATUS_TO_FHIR.get(report.get("status"))
    if not status:
        raise ValueError(f"RIS report is {report.get('status')}, not final")
    return {
        "resourceType": "DiagnosticReport",
        "id": f"rad-{report['id']}",
        "identifier": [{"system": "urn:openhis:ris-report", "value": str(report["id"])}],
        "status": status,
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0074",
                                   "code": "RAD", "display": "Radiology"}]}],
        "code": {"coding": [_RADIOLOGY_RESULTS],
                 "text": f"{report.get('modality') or 'Radiology'} Report"},
        "subject": {"reference": f"Patient/{patient_fhir_id}"},
        # SQLite UTC timestamp, constant for a given report, addenda included.
        # Reports created directly as FINAL may have no finalisation date.
        "issued": (report["finalized_at"] or report["created_at"]).replace(" ", "T") + "Z",
        "conclusion": report.get("impression"),
        "presentedForm": [{"contentType": "text/plain",
                           "data": _b64(report.get("findings") or "")}],
    }

_SHORTENED = '[SHORTENED - full text in the linked "Radiology results" observation]\n'


def to_fhir_conclusion_text(report: dict) -> dict:
    """FHIR Observation holding the whole conclusion of a FHIR DiagnosticReport."""
    return {
        "resourceType": "Observation",
        "status": report["status"],
        "code": report["code"],
        "subject": report["subject"],
        "effectiveDateTime": report["issued"],
        "valueString": report["conclusion"],
    }


def shorten_conclusion(report: dict, limit: int, text_id: str) -> dict:
    """The same report with the start of its conclusion, marked as shortened and
    linked to the Observation that holds all of it."""
    return {
        **report,
        "conclusion": (_SHORTENED + report["conclusion"])[:limit],
        "result": [{"reference": f"Observation/{text_id}"}],
    }


def _try_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode()).decode()
