import httpx

# System of the identifier that holds the MRN of a patient read from the MPI.
MRN_SYSTEM = "urn:openhis:mrn"


def mrn_identifier(patient: dict) -> dict:
    """The identifier of a FHIR Patient that every other system must know, {} if
    it has none.

    OpenMRS gives each patient an "OpenMRS ID", marked as the preferred one. A
    patient registered from an HL7 message also has the MRN of the hospital, as
    "Legacy ID": this is the one that the next messages will use.
    """
    def rank(i: dict) -> int:
        if i.get("type", {}).get("text") == "Legacy ID" or i.get("system") == MRN_SYSTEM:
            return 0
        return 1 if i.get("use") == "official" else 2
    return min((i for i in patient.get("identifier", []) if i.get("value")),
               key=rank, default={})


def patient_mrn(patient: dict) -> str:
    return mrn_identifier(patient).get("value", "")


def demographics(patient: dict) -> dict:
    """Name, birth date and sex of a FHIR Patient."""
    name = (patient.get("name") or [{}])[0]
    return {
        "firstname": (name.get("given") or [""])[0],
        "lastname":  name.get("family", ""),
        "birthdate": patient.get("birthDate"),
        "sex":       patient.get("gender"),
    }


def full_name(patient: dict) -> str:
    name = (patient.get("name") or [{}])[0]
    return " ".join([*name.get("given", []), name.get("family", "")]).strip()


def next_page(bundle: dict) -> dict:
    """Parameters that give the next page of a FHIR search, {} after the last.

    Only the parameters: the link starts with the public address of the site,
    which may not lead anywhere from here.
    """
    following = next((link["url"] for link in bundle.get("link", [])
                      if link["relation"] == "next"), "")
    return dict(httpx.URL(following).params)


def created_id(response: httpx.Response, rtype: str) -> str:
    """Id of a FHIR resource a server has just created, "created" if it gives none.

    OpenELIS returns 201 with an EMPTY body — the created resource id only
    rides in the Location header (when at all). Treating that as a failure
    makes the caller retry and create duplicates.
    """
    new_id = None
    if response.content:
        try:
            new_id = response.json().get("id")
        except ValueError:
            pass
    if not new_id:
        loc = response.headers.get("Location") or response.headers.get("Content-Location") or ""
        parts = [p for p in loc.split("/") if p]
        if rtype in parts and len(parts) > parts.index(rtype) + 1:
            new_id = parts[parts.index(rtype) + 1]
    return new_id or "created"
