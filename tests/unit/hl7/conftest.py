import json, os, sys, pytest
from pathlib import Path

import fakeredis
import httpx
import respx

FHIR = "http://localhost:19999/openmrs/ws/fhir2/R4"

@pytest.fixture(autouse=True)
def fresh_db():
    """Setup fresh hl7 database for each test"""
    hl7_path = str(Path(__file__).parent.parent.parent.parent / "services" / "hl7")
    # Per-process path: concurrent pytest runs (e.g. parallel CI shards or
    # agents) sharing a fixed /tmp/test_hl7.db corrupt each other's WAL.
    test_db = f"/tmp/test_hl7_{os.getpid()}.db"

    mods_to_remove = [m for m in sys.modules.keys()
                      if m.startswith(('hl7_', 'routers', 'handlers', 'mllp',
                                       'parser', 'builder', 'bus_consumer'))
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
        mock.create = mock.post(f"{FHIR}/Patient").mock(
            return_value=httpx.Response(201, json={"id": "uuid-1"}))
        mock.encounter = mock.post(f"{FHIR}/Encounter").mock(
            return_value=httpx.Response(201, json={"id": "enc-1"}))
        yield mock
