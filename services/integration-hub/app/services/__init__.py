import httpx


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
