"""
Failed sign-ins are limited per MRN (DEF-014): MRN + birth date is all a login
asks for, so the birth date must not be guessable.
"""
import asyncio
import sys
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

OMRS_PATIENT = "http://openmrs-test:9999/openmrs/ws/fhir2/R4/Patient"
RIGHT, WRONG = "1985-03-15", "1990-01-01"


def _bundle(mrn, patient_id="P-001"):
    return {"resourceType": "Bundle", "entry": [{"resource": {
        "resourceType": "Patient", "id": patient_id, "birthDate": RIGHT,
        "name": [{"given": ["Jane"], "family": "Doe"}],
        "identifier": [{"value": mrn}],
    }}]}


def _search(request):
    """OpenMRS identifier search: case-insensitive, and FHIR's comma means OR."""
    typed = [v.casefold() for v in request.url.params["identifier"].split(",")]
    for mrn, pid in (("MRN-001", "P-001"), ("MRN-002", "P-002")):
        if mrn.casefold() in typed:
            return httpx.Response(200, json=_bundle(mrn, pid))
    return httpx.Response(200, json={"resourceType": "Bundle", "entry": []})


@pytest.fixture
def openmrs():
    with respx.mock(assert_all_called=False) as mock:
        yield mock.get(OMRS_PATIENT).mock(side_effect=_search)


@pytest.fixture
def clock(monkeypatch):
    """Move time forward for the limiter only: clock(seconds)."""
    import auth
    offset = [0]

    class _Time:
        @staticmethod
        def time():
            return time.time() + offset[0]
    monkeypatch.setattr(auth, "time", _Time)

    def advance(seconds):
        offset[0] += seconds
    return advance


def _login(client, mrn="MRN-001", dob=WRONG, headers=None):
    return client.post("/api/auth/login", headers=headers,
                       json={"mrn": mrn, "birthdate": dob})


def _block(client, mrn="MRN-001"):
    assert [_login(client, mrn).status_code for _ in range(5)] == [401] * 5


def test_sixth_attempt_is_refused_with_retry_after(client, openmrs):
    _block(client)
    r = _login(client)
    assert r.status_code == 429
    assert 0 < int(r.headers["retry-after"]) <= 15 * 60


def test_right_answer_is_not_revealed_while_blocked(client, openmrs):
    _block(client)
    wrong, right = _login(client), _login(client, dob=RIGHT)
    assert (right.status_code, right.json()) == (wrong.status_code, wrong.json())
    assert right.status_code == 429


def test_changing_headers_does_not_help(client, openmrs):
    codes = [_login(client, headers={"X-Forwarded-For": f"10.0.0.{i}",
                                     "X-Real-IP": f"10.0.0.{i}",
                                     "User-Agent": f"ua-{i}"}).status_code
             for i in range(8)]
    assert codes == [401] * 5 + [429] * 3


def test_respelling_the_mrn_does_not_help(client, openmrs):
    spellings = ["MRN-001", "mrn-001", " Mrn-001 ", "mRN-001", "MRN-001"]
    assert [_login(client, m).status_code for m in spellings] == [401] * 5
    assert _login(client, "mrn-001", RIGHT).status_code == 429
    # A FHIR "OR" search finds the patient but is not an MRN anyone was given.
    assert _login(client, "MRN-001,zzz", RIGHT).status_code == 401


def test_login_ignores_mrn_case(client, openmrs):
    from auth import validate_session
    r = _login(client, "mrn-001", RIGHT)
    assert r.status_code == 200
    # The session keeps the recorded spelling: /api/me/imaging matches on it.
    assert validate_session(r.json()["token"])["patient_mrn"] == "MRN-001"


def test_unknown_mrn_answers_like_a_known_one(client, openmrs):
    known   = [_login(client, "MRN-001") for _ in range(7)]
    unknown = [_login(client, "NOBODY")  for _ in range(7)]
    assert ([(r.status_code, r.json(), "retry-after" in r.headers) for r in known]
            == [(r.status_code, r.json(), "retry-after" in r.headers) for r in unknown])


def test_only_the_attacked_mrn_is_blocked(client, openmrs):
    before = _login(client, dob=RIGHT).json()["token"]
    _block(client)
    assert _login(client, "MRN-002", RIGHT).status_code == 200
    # The victim's open session keeps working.
    assert client.get("/api/me/appointments/requests",
                      headers={"Authorization": f"Bearer {before}"}).status_code == 200


def test_block_survives_a_restart(client, openmrs):
    _block(client)
    for name in ("main", "auth", "database", "routers", "routers.auth", "routers.me"):
        sys.modules.pop(name, None)
    from main import app
    with TestClient(app, raise_server_exceptions=False) as restarted:
        assert _login(restarted, dob=RIGHT).status_code == 429


def test_success_clears_the_count(client, openmrs):
    for _ in range(3):
        assert [_login(client).status_code for _ in range(4)] == [401] * 4
        assert _login(client, dob=RIGHT).status_code == 200


def test_block_expires_then_doubles_and_is_capped(client, openmrs, clock):
    _block(client)
    waits = []
    for _ in range(9):
        r = _login(client)
        assert r.status_code == 429
        waits.append(round(int(r.headers["retry-after"]) / 60))
        clock(int(r.headers["retry-after"]) + 1)
        assert _login(client).status_code == 401     # one try, then blocked again
    assert waits == [15, 30, 60, 120, 240, 480, 960, 1440, 1440]


def test_failures_are_forgotten_and_purged_after_a_quiet_day(client, openmrs, clock):
    from auth import purge_expired
    from database import get_db
    _block(client)
    clock(15 * 60 + 24 * 3600 + 1)
    assert [_login(client).status_code for _ in range(5)] == [401] * 5
    purge_expired()
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0] == 1
    clock(15 * 60 + 24 * 3600 + 1)
    purge_expired()
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0] == 0


@pytest.mark.parametrize("outage", [
    [httpx.Response(500)] * 8,
    [httpx.Response(302, headers={"Location": "/login"})] * 8,
    [httpx.Response(401)] * 8,
    [httpx.Response(200, text="<html>login</html>")] * 8,
    httpx.ConnectError("down"),
], ids=["500", "sso-redirect", "401", "html", "unreachable"])
def test_outage_is_a_503_and_costs_no_attempt(client, openmrs, outage):
    openmrs.mock(side_effect=outage)
    assert {_login(client, dob=RIGHT).status_code for _ in range(8)} == {503}
    openmrs.mock(side_effect=_search)
    assert _login(client, dob=RIGHT).status_code == 200


def test_parallel_guesses_share_the_limit(client, openmrs):
    """Every request looks the patient up before any failure is recorded."""
    async def slow_search(request):
        await asyncio.sleep(0.05)
        return _search(request)
    openmrs.mock(side_effect=slow_search)

    async def burst():
        from main import app
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await asyncio.gather(*(
                c.post("/api/auth/login",
                       json={"mrn": "MRN-001", "birthdate": f"19{y}-01-01"})
                for y in range(10, 40)))
    codes = sorted(r.status_code for r in asyncio.run(burst()))
    assert codes == [401] * 5 + [429] * 25
