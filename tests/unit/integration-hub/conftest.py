"""
Fixtures for integration-hub unit tests.

The hub is a package (app/) so we add services/integration-hub to sys.path
and import via `from app.main import app`.

`world` + `start` run the hub against fake neighbours: only HTTP (respx),
Redis (fakeredis), Odoo's XML-RPC proxy and the clock are replaced.
"""
import asyncio, importlib, json, os, sys, pytest
from datetime import datetime, timezone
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
LINK    = "http://openelis-global.org/pat_stNumber"
# As OpenELIS writes it: `subject` is its own id of the patient.
RESULT  = {"resourceType": "DiagnosticReport", "id": "LAB-1", "status": "final",
           "code": {"coding": [{"system": "http://loinc.org", "code": "718-7"}]},
           "subject": {"reference": "Patient/oe-9"},
           "basedOn": [{"reference": "ServiceRequest/LAB-1"}],
           "result": [{"reference": "Observation/obs-1"}]}


class World:
    """The systems around the hub, each with an on/off switch."""

    def __init__(self, router):
        self.up = {"openmrs_read": True, "openmrs_write": True, "openelis": True, "odoo": True}
        self.writes: list[str] = []
        self.patient = PATIENT
        self.recent = [PATIENT["id"]]          # patients the next poll lists
        # What OpenELIS copies to its store. RESULT is about this one, PAT-9.
        self.closed: list[str] = []            # sessions ended: "app:username"
        self.oe_patients: list[dict] = [
            {"resourceType": "Patient", "id": "oe-9", "identifier": [{"system": LINK, "value": "PAT-9"}]}]
        self.stored: dict[str, dict] = {}      # orders put in this store
        self.tasks: dict[str, dict] = {}       # what makes OpenELIS import them
        self.practitioners: dict[str, dict] = {}
        self.reports: list[dict] = []          # DiagnosticReports created in OpenMRS
        self.status = 503
        self.body = None        # JSON that comes with the status above
        self.now = 1_800_000_000.0
        self.redis_server = fakeredis.FakeServer()
        self.orders: list[dict] = []           # as the FHIR API gives them
        self.order_details: dict[str, dict] = {}   # what only the REST API gives
        self.providers = {"pr-1": {"resourceType": "Practitioner", "id": "pr-1"}}
        self.page = 100
        self.add_order("ORDER-1")
        router.route(host="openmrs-hub-test").mock(side_effect=self._openmrs)
        router.route(host="openelis-hub-test").mock(side_effect=self._openelis)
        router.route(host="oe-fhir-store").mock(side_effect=self._store)

    def _bundle(self, *resources):
        return httpx.Response(200, json={"entry": [{"resource": r} for r in resources]})

    def add_order(self, oid, name="Haemoglobin", concept_class="Test", loinc="718-7",
                  status="active", age=60, start="2027-01-15T07:59:00+00:00", **details):
        """Record an order in OpenMRS, `age` seconds ago."""
        codings = [{"code": "21AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "display": name}]
        if loinc:
            codings.append({"system": "http://loinc.org", "code": loinc})
        self.orders.append({
            "resourceType": "ServiceRequest", "id": oid,
            "meta": {"lastUpdated": datetime.fromtimestamp(self.now - age, timezone.utc)
                     .isoformat(timespec="milliseconds")},
            "text": {"status": "generated", "div": "<div/>"},
            "identifier": [{"use": "usual", "value": f"ORD-{len(self.orders) + 1}",
                            "type": {"coding": [{"code": "PLAC"}]}}],
            "status": status, "intent": "order",
            "code": {"coding": codings, "text": name},
            "subject": {"reference": f"Patient/{self.patient['id']}", "type": "Patient"},
            "encounter": {"reference": "Encounter/enc-1", "type": "Encounter"},
            "occurrencePeriod": {"start": start},
            "requester": {"reference": "Practitioner/pr-1", "display": "Dr Grey"}})
        self.order_details[oid] = {
            "urgency": "ROUTINE", "laterality": None, "clinicalHistory": None,
            "instructions": None, "commentToFulfiller": None,
            "concept": {"display": name, "conceptClass": {"name": concept_class}}, **details}

    def _search_orders(self, req):
        """The search of OpenMRS: few parameters, no sorting, and links that
        start with the public address of the site."""
        params = dict(req.url.params)
        start = int(params.pop("_getpagesoffset", 0))
        if "_getpages" in params:
            since = params["_getpages"]
        elif set(params) - {"_count", "_lastUpdated"}:
            return httpx.Response(400)
        else:
            since = params["_lastUpdated"].removeprefix("ge")
        found = [o for o in self.orders if datetime.fromisoformat(o["meta"]["lastUpdated"])
                 >= datetime.fromisoformat(since)]
        end = start + self.page
        public = "http://localhost/openmrs/ws/fhir2/R4"
        links = [{"relation": "self", "url": f"{public}/ServiceRequest"}]
        if found[end:]:
            links.append({"relation": "next", "url":
                          f"{public}?{httpx.QueryParams(_getpages=since, _getpagesoffset=end)}"})
        return httpx.Response(200, json={
            "link": links, "entry": [{"resource": o} for o in found[start:end]]})

    def _openmrs(self, req):
        *_, parent, kind = req.url.path.split("/")
        if kind == "close-sessions.jsp":
            assert req.method == "GET" and req.headers["Authorization"] == "Bearer hub-token"
            return self._close("openmrs", req.url.params["username"], self.up["openmrs_write"])
        if req.method == "GET":
            if not self.up["openmrs_read"] and parent == "R4":     # the searches
                return httpx.Response(503)
            if kind == "Patient":
                return self._bundle(*([self.patient] if self.patient["id"] in self.recent else []))
            if kind in ("ServiceRequest", "R4"):
                return self._search_orders(req)
            one = {"Patient": {self.patient["id"]: self.patient, "PAT-9": {"id": "PAT-9"}},
                   "ServiceRequest": {o["id"]: o for o in self.orders},
                   "Practitioner": self.providers,
                   "order": self.order_details}[parent].get(kind)
            return httpx.Response(200, json=one) if one else httpx.Response(404)
        if not self.up["openmrs_write"]:
            return httpx.Response(self.status, json=self.body)
        if kind == "DiagnosticReport" and "basedOn" in json.loads(req.content):
            return httpx.Response(400)     # it does not have the request of OpenELIS
        self.writes.append(f"openmrs:{kind}")
        if kind == "DiagnosticReport":
            self.reports.append(json.loads(req.content))
        return httpx.Response(201, json={})

    def _close(self, app, username, up):
        if not up:
            return httpx.Response(self.status)
        self.closed.append(f"{app}:{username}")
        return httpx.Response(200, json={"closed": 0})      # nothing was open: still a success

    def _openelis(self, req):
        if req.url.path == "/OpenELIS-Global/close-sessions.jsp":
            assert req.method == "POST" and req.headers["Authorization"].startswith("Basic ")
            return self._close("openelis", httpx.QueryParams(req.content.decode())["username"],
                               self.up["openelis"])
        if not self.up["openelis"]:
            return httpx.Response(self.status)
        if req.method == "GET":
            return self._bundle()
        kind = req.url.path.split("/")[-1]
        if kind != "Patient":
            return httpx.Response(404)     # its FHIR servlet takes nothing else
        self.writes.append(f"openelis:{kind}")
        patient = {**json.loads(req.content), "id": f"oe-{len(self.oe_patients)}"}
        self.oe_patients.append(patient)
        return httpx.Response(201, json=patient)

    def _store(self, req):
        *_, parent, kind = req.url.path.split("/")
        if req.method == "POST":
            if not self.up["openelis"]:
                return httpx.Response(self.status)
            assert kind == "fhir", "one transaction: OpenELIS never sees half an order"
            for entry in json.loads(req.content)["entry"]:
                resource, rtype = entry["resource"], entry["resource"]["resourceType"]
                assert entry["request"] == {"method": "PUT", "url": f"{rtype}/{resource['id']}"}
                if rtype == "Task":
                    # OpenELIS rejects, as a duplicate, an order it is asked for again.
                    assert resource["id"] not in self.tasks
                    self.tasks[resource["id"]] = resource
                elif rtype == "ServiceRequest":
                    self.writes.append("openelis:ServiceRequest")
                    self.stored[resource["id"]] = resource
                elif rtype == "Practitioner":
                    self.practitioners[resource["id"]] = resource
            return httpx.Response(200, json={"resourceType": "Bundle"})
        if parent == "Task":
            return httpx.Response(200, json=self.tasks[kind]) if kind in self.tasks \
                else httpx.Response(404)
        if kind == "Task":
            return self._bundle(*(t for t in self.tasks.values()
                                  if t["status"] == req.url.params["status"]
                                  and t["owner"]["reference"] == req.url.params["owner"]))
        if parent == "Patient":
            one = [p for p in self.oe_patients if p["id"] == kind]
            return httpx.Response(200, json=one[0]) if one else httpx.Response(404)
        if kind == "Patient":
            system, value = req.url.params["identifier"].split("|")
            return self._bundle(*(p for p in self.oe_patients
                                  if {"system": system, "value": value} in p["identifier"]))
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
