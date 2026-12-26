from app.services import patient_mrn

_SEX = {"male": "M", "female": "F", "other": "O"}


def to_imaging_order_event(sr: dict, order: dict, patient: dict) -> dict:
    """OpenMRS order (FHIR resource and REST details) and its FHIR Patient →
    payload of an imaging_order.routed event.

    OpenMRS knows neither the modality nor the body part: `exam` is the name of
    what was ordered. Its order number is not an accession number either. Nothing
    is deduced for the RIS.
    """
    mrn = patient_mrn(patient)
    if not mrn:
        raise ValueError("the patient of this order has no MRN")
    name = (patient.get("name") or [{}])[0]
    details = [
        order["clinicalHistory"],
        order["instructions"] and f"Instructions: {order['instructions']}",
        order["commentToFulfiller"] and f"Comment: {order['commentToFulfiller']}",
    ]
    return {
        "omrs_id":        sr["id"],
        "mrn":            mrn,
        "patient_name":   " ".join([*name.get("given", []), name.get("family", "")]).strip() or mrn,
        "birth_date":     patient.get("birthDate"),
        "sex":            _SEX.get(patient.get("gender"), "U"),
        "exam":           " - ".join(filter(None, [order["concept"]["display"], order["laterality"]])),
        "priority":       "STAT" if order["urgency"] == "STAT" else "ROUTINE",
        "scheduled_date": (sr["occurrencePeriod"]["start"]
                           if order["urgency"] == "ON_SCHEDULED_DATE" else None),
        "requesting_physician": sr.get("requester", {}).get("display"),
        "clinical_info":  "\n".join(filter(None, details)) or None,
    }
