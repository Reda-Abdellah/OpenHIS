"""
"Could not load" is never served as "nothing to report" (DEF-015): an upstream
failure and an empty record must be two different answers.
"""
import httpx
import pytest
import respx

FAILURES = {
    "500": {"return_value": httpx.Response(500)},
    "401": {"return_value": httpx.Response(401)},
    "sso-redirect": {"return_value": httpx.Response(302, headers={"Location": "/login"})},
    "html": {"return_value": httpx.Response(200, text="<html>login</html>")},
    "timeout": {"side_effect": httpx.ReadTimeout("slow")},
    "unreachable": {"side_effect": httpx.ConnectError("down")},
}
EMPTY = {"resourceType": "Bundle", "total": 0, "entry": []}
HUB = "http://hub-test:9999/api/context/patients/P-001"


@pytest.fixture
def upstream():
    """One route per upstream host, answering "nothing on record" by default."""
    with respx.mock(assert_all_called=False) as mock:
        yield {
            "openmrs": mock.route(host="openmrs-test").respond(json=EMPTY),
            "lab":     mock.get(f"{HUB}/lab-reports").respond(json={"reports": [], "pending": 0}),
            "imaging": mock.get(f"{HUB}/imaging").respond(json=[]),
            "book":    mock.get(f"{HUB}/appointments").respond(json=[]),
        }


LISTS = [("appointments", "book"), ("diagnoses", "openmrs"),
         ("allergies", "openmrs"), ("results", "lab"), ("imaging", "imaging")]


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("path, source", LISTS)
def test_failed_read_is_503(client, auth_headers, upstream, path, source, failure):
    upstream[source].mock(**FAILURES[failure])
    r = client.get(f"/api/me/{path}", headers=auth_headers)
    assert r.status_code == 503
    assert r.json() == {"detail": "Health records temporarily unavailable"}


@pytest.mark.parametrize("path", [path for path, _ in LISTS])
def test_empty_record_is_an_empty_list(client, auth_headers, upstream, path):
    r = client.get(f"/api/me/{path}", headers=auth_headers)
    assert (r.status_code, r.json()) == (200, [])


def test_profile_is_503_when_openmrs_is_down(client, auth_headers, upstream):
    upstream["openmrs"].mock(**FAILURES["500"])
    assert client.get("/api/me", headers=auth_headers).status_code == 503


def test_summary_marks_only_the_source_that_failed(client, auth_headers, upstream):
    def summary():
        r = client.get("/api/me/summary", headers=auth_headers)
        assert r.status_code == 200
        return r.json()["upcoming_appointments"], r.json()["pending_results"]

    assert summary() == (0, 0)
    upstream["lab"].mock(**FAILURES["unreachable"])
    assert summary() == (0, None)
    upstream["book"].mock(**FAILURES["500"])
    assert summary() == (None, None)


@pytest.mark.parametrize("status", [
    403,    # role patient-context not granted
    404,    # hub older than these reads
    409,    # the hub is not certain who the patient is
    503,    # laboratory or RIS down
])
@pytest.mark.parametrize("path, source", [("results", "lab"), ("imaging", "imaging"), ("appointments", "book")])
def test_refusal_of_the_hub_is_a_failure(client, auth_headers, upstream, path, source, status):
    upstream[source].respond(status, json={"detail": "internal reason"})
    r = client.get(f"/api/me/{path}", headers=auth_headers)
    assert (r.status_code, r.json()) == (
        503, {"detail": "Health records temporarily unavailable"})
