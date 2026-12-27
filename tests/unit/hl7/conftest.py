import json, os, re, sys, pytest
from pathlib import Path

import fakeredis
import httpx
import respx

FHIR = "http://localhost:19999/openmrs/ws/fhir2/R4"
REST = "http://localhost:19999/openmrs/ws/rest/v1"

@pytest.fixture(autouse=True)
def fresh_db():
    """Setup fresh hl7 database for each test"""
    hl7_path = str(Path(__file__).parent.parent.parent.parent / "services" / "hl7")
    # Per-process path: concurrent pytest runs (e.g. parallel CI shards or
    # agents) sharing a fixed /tmp/test_hl7.db corrupt each other's WAL.
    test_db = f"/tmp/test_hl7_{os.getpid()}.db"

    mods_to_remove = [m for m in sys.modules.keys()
                      if m.startswith(('hl7_', 'routers', 'handlers', 'mllp',
                                       'parser', 'builder', 'bus_consumer', 'results_out'))
                      or m in ('main', 'database')]
    for mod in mods_to_remove:
        try:
            del sys.modules[mod]
        except KeyError:
            pass

    if hl7_path in sys.path:
        sys.path.remove(hl7_path)
    sys.path.insert(0, hl7_path)

    if os.path.exists(test_db):
        os.remove(test_db)

    os.environ['DB_PATH']         = test_db
    os.environ['MLLP_ENABLED']    = 'false'        # don't bind TCP port in tests
    # OpenMRS is unreachable unless a test asks for the `openmrs` fixture
    os.environ['OPENMRS_URL']     = 'http://localhost:19999'
    os.environ['OPENMRS_USER']    = 'admin'
    os.environ['OPENMRS_PASS']    = 'Admin123'

    from database import init_db
    init_db()

    yield

    if os.path.exists(test_db):
        os.remove(test_db)


@pytest.fixture
def client(fresh_db):
    from main import app
    from fastapi.testclient import TestClient
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def bus(monkeypatch):
    """Fake Redis behind handlers; `events()` lists what was published."""
    import handlers
    server = fakeredis.FakeServer()
    monkeypatch.setattr(handlers, "REDIS_URL", "redis://fake:6379")
    monkeypatch.setattr(
        handlers.aioredis, "from_url",
        lambda *a, **k: fakeredis.aioredis.FakeRedis(server=server, decode_responses=True))

    def events():
        entries = fakeredis.FakeRedis(server=server, decode_responses=True).xrange("openhis:events")
        return [(f["type"], json.loads(f["payload"])) for _, f in entries]

    events.server = server
    return events


@pytest.fixture
def openmrs():
    """OpenMRS that knows no patient and accepts every write."""
    with respx.mock(assert_all_called=False) as mock:
        mock.post(url__regex=r".*/protocol/openid-connect/token").mock(
            return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 300}))
        mock.search = mock.get(url__startswith=f"{FHIR}/Patient").mock(
            return_value=httpx.Response(200, json={"resourceType": "Bundle"}))
        mock.post(url__regex=rf"{REST}/idgen/identifiersource/[^/]+/identifier").mock(
            return_value=httpx.Response(201, json={"identifier": "100000Y"}))
        mock.get(url__startswith=f"{REST}/visit").mock(
            return_value=httpx.Response(200, json={"results": []}))
        mock.create = mock.post(f"{FHIR}/Patient").mock(
            return_value=httpx.Response(201, json={"id": "uuid-1"}))
        mock.encounter = mock.post(f"{FHIR}/Encounter").mock(
            return_value=httpx.Response(201, json={"id": "enc-1"}))
        yield mock


class FakeOpenMRS:
    """OpenMRS with patients and visits. Answers like the image of the emr profile
    did when these calls were tried on it, refusals included."""

    def __init__(self, mock):
        self.patients: dict[str, dict] = {}
        self.visits: dict[str, dict] = {}
        self.writes: list[str] = []
        mock.post(url__regex=r".*/protocol/openid-connect/token").mock(
            return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 300}))
        mock.post(url__regex=rf"{REST}/idgen/identifiersource/[^/]+/identifier").mock(
            return_value=httpx.Response(201, json={"identifier": "100000Y"}))
        mock.get(url__startswith=f"{FHIR}/Patient").mock(side_effect=self._search)
        mock.post(f"{FHIR}/Patient").mock(side_effect=self._create)
        mock.post(url__regex=rf"{REST}/person/(?P<uuid>[^/]+)$").mock(side_effect=self._update)
        self.encounter = mock.post(f"{FHIR}/Encounter").mock(side_effect=self._open)
        mock.get(url__regex=rf"{REST}/visit\?").mock(side_effect=self._list)
        mock.get(url__regex=rf"{REST}/visit/(?P<uuid>[^/?]+)").mock(side_effect=self._read)
        self.close = mock.post(url__regex=rf"{REST}/visit/(?P<uuid>[^/]+)$").mock(
            side_effect=self._close)

    def add_patient(self, *identifiers: str) -> dict:
        n = len(self.patients) + 1
        patient = {
            "resourceType": "Patient", "id": f"pat-{n}",
            "identifier": [{"value": i} for i in identifiers],
            "name": [{"id": f"name-{n}", "family": "DOE", "given": ["Jane", "Ellen"]},
                     {"id": f"alias-{n}", "family": "ROE", "given": ["Jane"]}],
            "gender": "female", "birthDate": "1980-05-17",
        }
        self.patients[patient["id"]] = patient
        return patient

    def open_visits(self) -> list[dict]:
        return [v for v in self.visits.values() if not v["stopDatetime"]]

    def _search(self, request):
        wanted = [re.sub(r"\\(.)", r"\1", v).lower()
                  for v in re.split(r"(?<!\\),", request.url.params["identifier"])]
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": [
            {"resource": p} for p in self.patients.values()
            if any(i["value"].lower() in wanted for i in p["identifier"])]})

    def _create(self, request):
        body = json.loads(request.content)
        types = {i.get("type", {}).get("text"): i["value"] for i in body["identifier"]}
        if types.get("OpenMRS ID") != "100000Y" or not body["name"][0]["given"][0]:
            return httpx.Response(422)
        self.writes.append("create")
        patient = self.add_patient()
        patient.update(body)
        return httpx.Response(201, json=patient)

    def _update(self, request, uuid):
        body, patient = json.loads(request.content), self.patients[uuid]
        self.writes.append("update")
        for change in body.get("names", []):
            name = next(n for n in patient["name"] if n["id"] == change["uuid"])
            name["family"] = change.get("familyName", name["family"])
            name["given"][0] = change.get("givenName", name["given"][0])
        if "birthdate" in body:
            assert re.fullmatch(r"\d{4}-\d\d-\d\d", body["birthdate"])
            estimated = body["birthdateEstimated"]
            patient["birthDate"] = body["birthdate"][:4 if estimated else 10]
        if "gender" in body:
            patient["gender"] = {"M": "male", "F": "female", "U": "unknown"}[body["gender"]]
        return httpx.Response(200, json={"uuid": uuid})

    def _open(self, request):
        body = json.loads(request.content)
        patient = body["subject"]["reference"].removeprefix("Patient/")
        if not body.get("type") or any(v["patient"] == patient for v in self.open_visits()):
            return httpx.Response(400)
        self.writes.append("open")
        uuid = f"visit-{len(self.visits) + 1}"
        self.visits[uuid] = {"uuid": uuid, "patient": patient, "type": body["type"],
                             "startDatetime": body["period"]["start"], "stopDatetime": None}
        return httpx.Response(201, json={"id": uuid})

    def _list(self, request):
        assert request.url.params["includeInactive"] == "false"
        return httpx.Response(200, json={"results": [
            v for v in self.open_visits() if v["patient"] == request.url.params["patient"]]})

    def _read(self, request, uuid):
        return httpx.Response(200, json=self.visits[uuid])

    def _close(self, request, uuid):
        self.writes.append("close")
        self.visits[uuid]["stopDatetime"] = json.loads(request.content)["stopDatetime"]
        return httpx.Response(200, json=self.visits[uuid])


@pytest.fixture
def omrs():
    with respx.mock(assert_all_called=False) as mock:
        yield FakeOpenMRS(mock)
