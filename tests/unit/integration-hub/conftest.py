"""
Fixtures for integration-hub unit tests.

The hub is a package (app/) so we add services/integration-hub to sys.path
and import via `from app.main import app`.

`world` + `start` run the hub against fake neighbours: only HTTP (respx),
Redis (fakeredis), Odoo's XML-RPC proxy and the clock are replaced.
"""
import asyncio, importlib, os, sys, pytest
from pathlib import Path

import fakeredis.aioredis
import httpx
import respx

HUB_PATH = str(Path(__file__).parent.parent.parent.parent / "services" / "integration-hub")


def _clear_hub_modules():
    for mod in list(sys.modules.keys()):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_DB_PATH",          str(tmp_path / "hub-audit.db"))
    monkeypatch.setenv("ROOT_PATH",              "")
    monkeypatch.setenv("OPENMRS_URL",            "http://openmrs-hub-test:9998")
    monkeypatch.setenv("OPENELIS_URL",           "http://openelis-hub-test:9998")
    monkeypatch.setenv("ODOO_URL",               "http://odoo-hub-test:9998")
    monkeypatch.setenv("ODOO_DB",                "odoo")
    monkeypatch.setenv("ODOO_ADMIN_PASS",        "test-odoo-pass")
    monkeypatch.setenv("POLL_INTERVAL_S",        "99999")

    if HUB_PATH not in sys.path:
        sys.path.insert(0, HUB_PATH)

    _clear_hub_modules()

    from app.main import app
    from app import worker

    async def never_poll():
        """The loop runs its first cycle at startup, whatever the interval."""
    monkeypatch.setattr(worker, "poll_loop", never_poll)

    from fastapi.testclient import TestClient
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def keycloak():
    """respx router that already answers the hub's service-account token call."""
    with respx.mock(assert_all_called=False) as router:
        router.post(os.environ["KEYCLOAK_TOKEN_URL"]).mock(
            return_value=httpx.Response(200, json={"access_token": "hub-token", "expires_in": 300}))
        yield router


PATIENT = {"resourceType": "Patient", "id": "PAT-1", "identifier": [{"value": "MRN-1"}],
           "name": [{"family": "A", "given": ["B"]}]}
ORDER   = {"resourceType": "ServiceRequest", "id": "ORDER-1", "identifier": [{"value": "SR-1"}]}
RESULT  = {"resourceType": "DiagnosticReport", "id": "LAB-1", "status": "final",
           "subject": {"reference": "Patient/PAT-1"}}


class World:
    """The systems around the hub, each with an on/off switch."""

    def __init__(self, router):
        self.up = {"openmrs_read": True, "openmrs_write": True, "openelis": True, "odoo": True}
        self.writes: list[str] = []
        self.patient = PATIENT
        self.status = 503
        self.body = None        # JSON that comes with the status above
        self.now = 1_800_000_000.0
        self.redis_server = fakeredis.FakeServer()
        router.route(host="openmrs-hub-test").mock(side_effect=self._openmrs)
        router.route(host="openelis-hub-test").mock(side_effect=self._openelis)
        router.route(host="oe-fhir-store").mock(side_effect=self._store)

    def _bundle(self, *resources):
        return httpx.Response(200, json={"entry": [{"resource": r} for r in resources]})

    def _openmrs(self, req):
        kind = req.url.path.split("/")[-1]
        if req.method == "GET":
            if not self.up["openmrs_read"]:
                return httpx.Response(503)
            return self._bundle({"Patient": self.patient, "ServiceRequest": ORDER}[kind])
        if not self.up["openmrs_write"]:
            return httpx.Response(self.status, json=self.body)
        self.writes.append(f"openmrs:{kind}")
        return httpx.Response(201, json={})

    def _openelis(self, req):
        if not self.up["openelis"]:
            return httpx.Response(self.status)
        if req.method == "GET":
            return self._bundle()
        self.writes.append(f"openelis:{req.url.path.split('/')[-1]}")
        return httpx.Response(201, json={"id": "oe-1"})

    def _store(self, req):
        return self._bundle(RESULT)

    # Odoo's XML-RPC proxy
    def authenticate(self, *_):
        if not self.up["odoo"]:
            raise ConnectionRefusedError("odoo refused")
        return 2

    def execute_kw(self, _db, _uid, _pw, model, method, *_):
        if method == "search":
            return []
        self.writes.append(f"odoo:{model}")
        return 7


@pytest.fixture
def world(keycloak, tmp_path, monkeypatch):
    for key, value in {
        "AUDIT_DB_PATH": str(tmp_path / "hub-audit.db"), "ROOT_PATH": "",
        "OPENMRS_URL": "http://openmrs-hub-test:9998",
        "OPENELIS_URL": "http://openelis-hub-test:9998",
        "ODOO_URL": "http://odoo-hub-test:9998", "ODOO_DB": "odoo", "ODOO_ADMIN_PASS": "x",
        "POLL_INTERVAL_S": "99999", "REDIS_URL": "redis://fake-hub-test:6379",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("OPENHIS_PROFILES", raising=False)
    monkeypatch.syspath_prepend(HUB_PATH)
    w = World(keycloak)
    monkeypatch.setattr("time.time", lambda: w.now)
    yield w
    _clear_hub_modules()


class Hub:
    """A freshly started hub process: nothing in memory, same disk and Redis."""

    def __init__(self, world, monkeypatch):
        _clear_hub_modules()
        self.main   = importlib.import_module("app.main")
        self.worker = importlib.import_module("app.worker")
        self.bus    = importlib.import_module("app.bus")
        self.audit  = importlib.import_module("app.db.audit")
        self.events = importlib.import_module("app.routers.events")
        self.consumer = importlib.import_module("app.bus_consumer")   # as main's lifespan does
        odoo = importlib.import_module("app.services.odoo")
        self.world = world
        self.published: list[tuple[str, dict]] = []
        monkeypatch.setattr(odoo, "_common", lambda: world)
        monkeypatch.setattr(odoo, "_models", lambda: world)

        async def publish(event_type, payload, source="integration-hub"):
            self.published.append((event_type, payload))
            return "0-1"
        monkeypatch.setattr(self.bus, "publish", publish)
        asyncio.run(self.audit.init_audit_db())

    def run(self, coro_fn, *args):
        async def scenario():
            self.worker._redis = fakeredis.aioredis.FakeRedis(
                server=self.world.redis_server, decode_responses=True)
            return await coro_fn(*args)
        return asyncio.run(scenario())

    def poll(self, *args):
        return self.run(self.worker.poll_once, *args)

    def rows(self, **match):
        events = self.run(lambda: self.audit.query_events(limit=500))
        return [e for e in events if all(e[k] == v for k, v in match.items())]

    def topics(self):
        return [t for t, _ in self.published]


@pytest.fixture
def start(world, monkeypatch):
    return lambda: Hub(world, monkeypatch)
