# "amended" rather than its narrower "appended": OpenMRS does not know the
# latter and would store "unknown".
_RIS_STATUS_TO_FHIR = {"FINAL": "final", "ADDENDUM": "amended"}

# UUID of the CIEL concept "Radiology results" (datatype Text). OpenMRS refuses a
# report without a concept of its dictionary; without a system, it reads the code
# as a concept UUID.
RADIOLOGY_RESULTS = {"code": "1392AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}


def _conclusion(report: dict) -> str:
    """What the clinician reads: OpenMRS shows neither the findings nor the
    recommendation. The impression ends with the addenda (GET /api/reports of the RIS),
    which may change the recommendation: they stay last."""
    text, *addenda = (report.get("impression") or "").split("--- ADDENDUM ", 1)
    text = text.strip() or (report.get("findings") or "").strip()
    if (report.get("recommendation") or "").strip():
        text += f"\n\n--- RECOMMENDATION ---\n{report['recommendation'].strip()}"
    return "\n\n".join([text, *(f"--- ADDENDUM {a.strip()}" for a in addenda)]).strip()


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
        "code": {"coding": [RADIOLOGY_RESULTS],
                 "text": f"{report.get('modality') or 'Radiology'} Report"},
        "subject": {"reference": f"Patient/{patient_fhir_id}"},
        # SQLite UTC timestamp, constant for a given report, addenda included.
        # Reports created directly as FINAL may have no finalisation date.
        "issued": (report["finalized_at"] or report["created_at"]).replace(" ", "T") + "Z",
        "conclusion": _conclusion(report),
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


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode()).decode()
