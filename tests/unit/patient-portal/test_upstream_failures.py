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
RIS_ORDER = {"id": 1, "modality": "CT", "body_part": "CHEST", "mrn": "MRN-001",
             "status": "COMPLETED", "accession_number": "ACC-001"}


@pytest.fixture
def upstream():
    """One route per upstream host, answering "nothing on record" by default."""
    with respx.mock(assert_all_called=False) as mock:
        yield {
            "openmrs":  mock.route(host="openmrs-test").respond(json=EMPTY),
            "openelis": mock.route(host="openelis-test").respond(json=EMPTY),
            "report":   mock.get("http://localhost:19999/api/reports/order/1").respond(404),
            "ris":      mock.route(host="localhost", port=19999).respond(json=[]),
        }


LISTS = [("appointments", "openmrs"), ("diagnoses", "openmrs"),
         ("allergies", "openmrs"), ("results", "openelis"), ("imaging", "ris")]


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
    upstream["openelis"].mock(**FAILURES["unreachable"])
    assert summary() == (0, None)
    upstream["openmrs"].mock(**FAILURES["500"])
    assert summary() == (None, None)


def test_missing_imaging_report_is_not_a_failure(client, auth_headers, upstream):
    """RIS answers 404 until a report is written: the study is listed without it."""
    upstream["ris"].respond(json=[RIS_ORDER])
    r = client.get("/api/me/imaging", headers=auth_headers)
    assert r.status_code == 200
    assert [("report" in o, o["id"]) for o in r.json()] == [(False, 1)]


@pytest.mark.parametrize("failure", FAILURES)
def test_unreadable_imaging_report_is_a_failure(client, auth_headers, upstream, failure):
    """Otherwise the page would tell the patient the report is still pending."""
    upstream["ris"].respond(json=[RIS_ORDER])
    upstream["report"].mock(**FAILURES[failure])
    assert client.get("/api/me/imaging", headers=auth_headers).status_code == 503


def test_missing_ris_order_list_is_a_failure(client, auth_headers, upstream):
    """404 on the list itself means the RIS is not there, not that it is empty."""
    upstream["ris"].respond(404)
    assert client.get("/api/me/imaging", headers=auth_headers).status_code == 503
