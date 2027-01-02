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
GUID    = "http://openelis-global.org/pat_guid"
NUMBER  = "http://openelis-global.org/pat_subjectNumber"
# As OpenELIS writes it: `subject` is its own id of the patient.
RESULT  = {"resourceType": "DiagnosticReport", "id": "LAB-1", "status": "final",
           "code": {"coding": [{"system": "http://loinc.org", "code": "718-7"}]},
           "subject": {"reference": "Patient/oe-9"},
           "basedOn": [{"reference": "ServiceRequest/LAB-1"}],
           "specimen": [{"reference": "Specimen/spec-1"}],
           "result": [{"reference": "Observation/obs-1"}]}
HB = "HGB(Whole Blood)"     # the name OpenELIS gives to the test 718-7


class World:
    """The systems around the hub, each with an on/off switch."""

    def __init__(self, router):
        self.up = {"openmrs_read": True, "openmrs_patient": True, "openmrs_write": True,
                   "openelis": True, "odoo": True}
        self.writes: list[str] = []
        self.patient = PATIENT
        self.recent = [PATIENT["id"]]          # patients the next poll lists
        self.kept: dict | None = None          # who has the number of PAT-9, that is gone
        self.gone: dict[str, dict] = {}        # what the REST API still says of what is gone
        self.registry: list[dict] = []         # all of them, read a page at a time
        self.broken_records: set[str] = set()  # the REST API fails on these
        self.purged: set[str] = set()          # deleted for good: it does not know them
        self.fails_at: dict[str, int] = {}     # only the nth time that it is asked for one
        self.holders: list[dict] = []          # who has a number, when the test has several patients
        self.page_size = 100
        self.mpi_links: list[dict] | None = []  # its links to OpenMRS, None: it is down
        self.partners: dict[int, dict] = {}    # of Odoo
        self.laboratory: dict[str, dict] = {}  # what only the pages of OpenELIS know
        self.locale = "fr-FR"
        self.page_refuses = False              # OpenELIS answers 200 all the same
        self.not_in_store: set[str] = set()    # patients that OpenELIS alone has (DEF-115)
        self.store_forgets = False             # the next ones will be so
        # What OpenELIS copies to its store. RESULT is about this one, PAT-9.
        self.closed: list[str] = []            # sessions ended: "app:username"
        self.oe_patients: list[dict] = [
            {"resourceType": "Patient", "id": "oe-9", "meta": {"versionId": "1"},
             "identifier": [{"system": LINK, "value": "PAT-9"}]}]
        self.stored: dict[str, dict] = {}      # orders put in this store
        self.tasks: dict[str, dict] = {}       # what makes OpenELIS import them
        self.practitioners: dict[str, dict] = {}
        self.oe_reports = {RESULT["id"]: RESULT}
        self.results: dict[str, dict] = {}     # Observations, one per id: their last version
        self.catalog = [("718-7", HB, "g/dl")]
        self.specimens = [{
            "resourceType": "Specimen", "id": "spec-1",
            "accessionIdentifier": {"system": "http://openelis-global.org/sampleItem_labNo",
                                    "value": "DEV01260000000000016-1"},
            "type": {"coding": [{"system": "http://openelis-global.org/sampleType",
                                 "code": "Whole Bld", "display": "Whole Blood"}]}}]
        self.reports: list[dict] = []          # DiagnosticReports created in OpenMRS
        self.values: dict[str, dict] = {}      # Observations created there and not deleted
        # Of its REST API, by LOINC code; "decimals" is not in its answer.
        self.concepts = {"718-7": [{
            "uuid": "21".ljust(36, "A"), "units": "g/dL", "datatype": {"name": "Numeric"},
            "mappings": [{"conceptMapType": {"name": "BROADER-THAN"},
                          "conceptReferenceTerm": {"code": "718-7"}}], "decimals": True}]}
        self.broken = None                     # a type of resource that OpenMRS fails to create
        self.lost_answer = None                # one that it creates, once, without an answer
        self.status = 503
        self.body = None        # JSON that comes with the status above
        self.now = 1_800_000_000.0
        self.redis_server = fakeredis.FakeServer()
        self.orders: list[dict] = []           # as the FHIR API gives them
        self.order_details: dict[str, dict] = {}   # what only the REST API gives
        self.providers = {"pr-1": {"resourceType": "Practitioner", "id": "pr-1"}}
        self.page = 100
        self.add_order("ORDER-1")
        self.validate("7.9")
        router.route(host="openmrs-hub-test").mock(side_effect=self._openmrs)
        router.route(host="openelis-hub-test").mock(side_effect=self._openelis)
        router.route(host="oe-fhir-store").mock(side_effect=self._store)
        router.get(url__regex=r"/api/crossref\?system=openmrs$").mock(
            side_effect=lambda _: httpx.Response(503) if self.mpi_links is None
            else httpx.Response(200, json=self.mpi_links))

    def _bundle(self, *resources):
        return httpx.Response(200, json={"entry": [{"resource": r} for r in resources]})

    def add_order(self, oid, name="Haemoglobin", concept_class="Test", loinc="718-7",
                  status="active", age=60, start="2027-01-15T07:59:00+00:00", replaces=None,
                  **details):
        """Record an order in OpenMRS, `age` seconds ago. With `replaces`, it changes
        another one, or stops it when its own status is "unknown"."""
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
        if replaces:
            self.orders[-1]["replaces"] = [{"reference": f"ServiceRequest/{replaces}"}]
            # OpenMRS does not change the date of the order that it ends.
            next(o for o in self.orders if o["id"] == replaces)["status"] = "completed"
        self.order_details[oid] = {
            "urgency": "ROUTINE", "laterality": None, "clinicalHistory": None,
            "instructions": None, "commentToFulfiller": None,
            "concept": {"display": name, "conceptClass": {"name": concept_class}}, **details}

    def validate(self, value, oid="obs-1", status="final", code="718-7", name=HB, unit=None):
        """The laboratory validates a result, or corrects it: the Observation gets
        a new version and its report does not change. A numeric result has a unit,
        a text has none: it is in the catalogue only."""
        version = int(self.results[oid]["meta"]["versionId"]) + 1 if oid in self.results else 1
        kind = {str: "valueString", dict: "valueCodeableConcept"}.get(type(value), "valueQuantity")
        self.results[oid] = {
            "resourceType": "Observation", "id": oid, "status": status,
            "meta": {"versionId": str(version), "lastUpdated": datetime.fromtimestamp(
                self.now, timezone.utc).isoformat(timespec="milliseconds")},
            "code": {"coding": [{"system": "http://loinc.org", "code": code, "display": name}]},
            "subject": {"reference": "Patient/oe-9"},
            "effectiveDateTime": "2026-12-27T00:00:00+00:00",
            kind: {"value": value, "unit": unit} if kind == "valueQuantity" else value}

    def merge(self, kept, reason="Merged with patient #8", number=8, gone="PAT-9"):
        """OpenMRS removes PAT-9, whose number goes to `kept`, its patient number 8. In a merge,
        it copies the values under new ids and leaves the reports where they are, without values."""
        self.kept = kept
        self.gone[gone] = {"patientId": 9, **self.gone.get(gone, {}), "voided": True,
                           "auditInfo": {"voidReason": reason}}
        self.gone[kept["id"]] = {"voided": False, "auditInfo": {}, "patientId": number}
        for old, value in list(self.values.items()):
            self.gone[old] = {
                "voided": True, "auditInfo": {"voidReason": "Merged from patient #9"},
                "concept": {"uuid": value["code"]["coding"][0]["code"]},
                "obsDatetime": value["effectiveDateTime"].replace("+00:00", ".000+0000"),
                "value": value.get("valueString", value.get("valueQuantity", {}).get("value"))}
            self.values[f"copy-of-{old}"] = {
                **self.values.pop(old), "id": f"copy-of-{old}", "status": "amended",
                "subject": {"reference": f"Patient/{kept['id']}"}}

    def shown(self):
        """What the clinician reads in OpenMRS, in the unit of the concept."""
        units = {c["uuid"]: c["units"] for cs in self.concepts.values() for c in cs}
        return [(v["valueQuantity"]["value"] if "valueQuantity" in v else v["valueString"],
                 units[v["code"]["coding"][0]["code"]]) for v in self.values.values()]

    def _search_results(self, req):
        params = dict(req.url.params)
        if "_id" in params:
            return self._bundle(*(self.results[i] for i in params["_id"].split(",")))
        start = int(params.pop("_getpagesoffset", 0))
        since = params["_getpages"] if "_getpages" in params else \
            params.get("_lastUpdated", "ge2000-01-01T00:00:00Z").removeprefix("ge")
        found = sorted((o for o in self.results.values() if o["status"] == "final"
                        and datetime.fromisoformat(o["meta"]["lastUpdated"])
                        >= datetime.fromisoformat(since)), key=lambda o: o["meta"]["lastUpdated"])
        page = found[start:start + self.page]
        about = [r for r in self.oe_reports.values()
                 if any(ref["reference"].endswith(f"/{o['id']}") for o in page for ref in r["result"])]
        links = [{"relation": "next", "url": "http://localhost/oe-fhir-store/fhir?" + str(
            httpx.QueryParams(_getpages=since, _getpagesoffset=start + self.page))}]
        return httpx.Response(200, json={
            "link": links if found[start + self.page:] else [],
            "entry": [{"resource": r} for r in (*page, *about)]})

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
            if not self.up["openmrs_read"] and kind in ("Patient", "ServiceRequest"):    # the polls
                return httpx.Response(503)
            if kind == "Patient" and "_getpagesoffset" in req.url.params:
                start, count = (int(req.url.params[k]) for k in ("_getpagesoffset", "_count"))
                return httpx.Response(200, json={"total": len(self.registry), "entry": [
                    {"resource": p} for p in self.registry[
                        start:start + min(count, self.page_size)]]})
            if self.kept and kind == "Patient" and "identifier" in req.url.params:
                return self._bundle(*[p for p in self.holders or [self.kept] if req.url.params["identifier"]
                                      in [i["value"] for i in p["identifier"]]])
            if parent in ("patient", "obs"):
                if kind in self.fails_at:
                    self.fails_at[kind] -= 1
                if kind in self.broken_records | self.purged or self.fails_at.get(kind) == 0:
                    return httpx.Response(404 if kind in self.purged else 500)
                return httpx.Response(200, json=self.gone.get(kind) or {
                    "voided": False, "auditInfo": {}, "patientId": 1000 + sum(kind.encode())})
            if self.kept and kind == "PAT-9":
                return httpx.Response(410)
            if kind == "Patient":
                return self._bundle(*([self.patient] if self.patient["id"] in self.recent else []))
            if kind in ("ServiceRequest", "R4"):
                return self._search_orders(req)
            if kind == "concept":
                assert req.url.params["source"] == "LOINC"
                return httpx.Response(200, json={
                    "results": self.concepts.get(req.url.params["code"], [])})
            if (parent, kind) == ("R4", "Observation"):
                asked = req.url.params
                return self._bundle(*(
                    o for o in self.values.values()
                    if (o["subject"]["reference"], o["code"]["coding"][0]["code"], o["effectiveDateTime"])
                    == (f"Patient/{asked['patient']}", asked["code"], asked["date"])))
            if (parent, kind) == ("R4", "DiagnosticReport"):
                asked = req.url.params
                return self._bundle(*(
                    r for r in self.reports if r["subject"]["reference"] == f"Patient/{asked['patient']}"
                    and (r.get("issued") == asked["issued"] if "issued" in asked else asked["code"] in [
                        f"{c.get('system')}|{c['code']}" for c in r["code"]["coding"]])))
            if parent == "DiagnosticReport":
                report = next(r for r in self.reports if r["id"] == kind)
                refs = [r for r in report.get("result", [])
                        if r["reference"].split("/")[1] in self.values]
                return httpx.Response(200, json={
                    "id": kind, "status": report["status"], **({"result": refs} if refs else {})})
            if parent == "Patient" and not self.up["openmrs_patient"]:
                return httpx.Response(503)
            one = {"Patient": {"PAT-9": {"id": "PAT-9", "identifier": [{"value": "MRN-9"}]},
                               self.patient["id"]: self.patient, **{p["id"]: p for p in self.holders}},
                   "ServiceRequest": {o["id"]: o for o in self.orders},
                   "Practitioner": self.providers,
                   "order": self.order_details}[parent].get(kind)
            return httpx.Response(200, json=one) if one else httpx.Response(404)
        if not self.up["openmrs_write"]:
            return httpx.Response(self.status, json=self.body)
        if kind == "DiagnosticReport" and "basedOn" in json.loads(req.content):
            return httpx.Response(400)     # it does not have the request of OpenELIS
        if self.broken in (kind, parent):
            return httpx.Response(503)
        if req.method == "DELETE":
            if kind in self.gone:
                return httpx.Response(410)
            del self.values[kind]
            self.gone[kind] = {"voided": True, "auditInfo": {"voidReason": "Voided via FHIR"}}
            return httpx.Response(200, json={})
        resource = json.loads(req.content)
        if refusal := self._refusal(resource):
            return httpx.Response(422, json={"resourceType": "OperationOutcome", "issue": [
                {"severity": "error", "diagnostics": f"'x' failed to validate with reason: {refusal}"}]})
        if req.method == "PUT":
            [report] = [r for r in self.reports if r["id"] == kind]
            report.clear()
            report.update(resource)
            return httpx.Response(200, json=resource)
        self.writes.append(f"openmrs:{kind}")
        resource["id"] = f"omrs-{len(self.writes)}"
        if kind == "DiagnosticReport":
            self.reports.append(resource)
        elif kind == "Observation":
            self.values[resource["id"]] = resource
        if self.lost_answer == kind:
            self.lost_answer = None
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(201, json=resource)

    def _refusal(self, resource):
        """The rules of OpenMRS that matter here."""
        coding = resource.get("code", {}).get("coding", [{}])
        if resource["resourceType"] == "DiagnosticReport":
            known = [c for c in coding if c.get("system") == "http://loinc.org"
                     and c.get("code") in self.concepts or c.get("code", "").startswith("1392AAA")]
            return None if known or "subject" not in resource else "diagnosticReport.error.codeRequired"
        if resource["resourceType"] != "Observation" or not coding[0]:
            return None
        [held] = [c for cs in self.concepts.values() for c in cs if c["uuid"] == coding[0]["code"]]
        expected = {"Numeric": "valueQuantity", "Text": "valueString"}[held["datatype"]["name"]]
        if expected not in resource:
            return "valueNumeric: Cannot be empty or null"
        if not held["decimals"] and resource["valueQuantity"]["value"] % 1:
            return "valueNumeric: Assigning decimal value is not allowed"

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
        if req.url.path == "/OpenELIS-Global/rest/TestCatalog":
            return httpx.Response(200, json={"testCatalogList": [
                {"localization": {"english": "A test without a code"}, "uom": "g/l"},
                *({"loinc": code, "localization": {"english": name}, "uom": unit}
                  for code, name, unit in self.catalog)]})
        kind = req.url.path.split("/")[-1]
        if "/rest/" in req.url.path:
            return self._page(req, kind)
        if req.method == "GET":
            one = [p for p in self.oe_patients if p["id"] == kind]
            # Its store alone says that a record was merged into another one.
            return httpx.Response(200, json={k: v for k, v in one[0].items() if k != "active"}) \
                if one else self._bundle()
        if req.method == "PUT":
            self.writes.append("openelis:put")
            body = json.loads(req.content)
            assert body["gender"] == "unknown", "it erases what the laboratory knows"
            next(p for p in self.oe_patients if p["id"] == kind).update(body)
            if not self.store_forgets:
                self.not_in_store.discard(kind)
            return httpx.Response(200, json=body)
        if kind != "Patient":
            return httpx.Response(404)     # its FHIR servlet takes nothing else
        self.writes.append(f"openelis:{kind}")
        patient = {**json.loads(req.content), "id": f"oe-{len(self.oe_patients)}",
                   "meta": {"versionId": "1"}}
        patient["identifier"].append({"system": GUID, "value": patient["id"]})
        self.oe_patients.append(patient)
        if self.store_forgets:
            self.not_in_store.add(patient["id"])
        return httpx.Response(201, json=patient)

    def _page(self, req, name):
        """The patient page of OpenELIS: a form with everything it knows, which it
        saves as a whole. It writes dates in the order of the site."""
        order = "%m/%d/%Y" if self.locale == "en-US" else "%d/%m/%Y"
        if name == "configuration-properties":
            return httpx.Response(200, json={"DEFAULT_DATE_LOCALE": self.locale})
        if name in ("patient-search", "patient-search-results"):
            [(field, wanted)] = req.url.params.items()
            field = {"STNumber": "stNumber"}.get(field, field)
            rows = [{"patientID": p["id"], "lastName": p.get("name", [{}])[0].get("family"),
                     "firstName": " ".join(p.get("name", [{}])[0].get("given", [])),
                     **{f: next((i["value"] for i in p["identifier"] if i.get("system") == system), None)
                        for f, system in (("guid", GUID), ("stNumber", LINK), ("subjectNumber", NUMBER))}}
                    for p in self.oe_patients]
            found = sorted((r for r in rows if wanted in (r[field] or "")),
                           key=lambda r: r["lastName"] or "")
            return httpx.Response(200, json=[{k: v for k, v in r.items() if v} for r in found]
                                  if name == "patient-search" else {"patientSearchResults": found[:100]})
        form = json.loads(req.content) if req.method == "POST" else {}
        [patient] = [p for p in self.oe_patients
                     if p["id"] == (form.get("patientPK") or req.url.params["patientID"])]
        if name == "patient-details":
            [who] = patient["name"]
            return httpx.Response(200, json={
                "patientPK": patient["id"], "firstName": " ".join(who["given"]),
                "lastName": who["family"],
                "gender": {"female": "F", "male": "M"}.get(patient.get("gender")),
                "birthDateForDisplay": datetime.fromisoformat(patient["birthDate"]).strftime(order)
                if "birthDate" in patient else "", **self.laboratory.get(patient["id"], {})})
        assert name == "PatientManagement"
        self.writes.append("openelis:page")
        if form["gender"] not in ("F", "M"):
            return httpx.Response(500, text="Check server logs")
        if not self.page_refuses:
            if not self.store_forgets:
                self.not_in_store.discard(patient["id"])
            self.laboratory[patient["id"]] = {k: v for k, v in form.items() if k == "mothersName"}
            patient["name"] = [{"family": form["lastName"], "given": [form["firstName"]]}]
            patient["gender"] = {"F": "female", "M": "male"}[form["gender"]]
            if form["birthDateForDisplay"]:
                patient["birthDate"] = datetime.strptime(
                    form["birthDateForDisplay"], order).replace(tzinfo=timezone.utc).date().isoformat()
        return httpx.Response(200)

    def _store(self, req):
        *_, parent, kind = req.url.path.split("/")
        if req.method == "POST":
            if not self.up["openelis"]:
                return httpx.Response(self.status)
            assert kind == "fhir", "one transaction: OpenELIS never sees half an order"
            entries = json.loads(req.content)["entry"]
            for entry in entries:
                resource, rtype = entry["resource"], entry["resource"]["resourceType"]
                expected = {"method": "PUT", "url": f"{rtype}/{resource['id']}"}
                if rtype == "Patient":
                    [now] = [p for p in self.oe_patients if p["id"] == resource["id"]]
                    if entry["request"].pop("ifMatch") != f'W/"{now["meta"]["versionId"]}"':
                        return httpx.Response(412)
                assert entry["request"] == expected
            for resource in (e["resource"] for e in entries):
                rtype = resource["resourceType"]
                if rtype == "Patient":
                    self.oe_patients = [resource if p["id"] == resource["id"] else p
                                        for p in self.oe_patients]
                elif rtype == "Task":
                    # OpenELIS rejects, as a duplicate, an order it is asked for again.
                    assert resource["id"] not in self.tasks
                    self.tasks[resource["id"]] = {**resource, "meta": {"versionId": "1"}}
                elif rtype == "ServiceRequest":
                    self.writes.append("openelis:ServiceRequest")
                    self.stored[resource["id"]] = resource
                elif rtype == "Practitioner":
                    self.practitioners[resource["id"]] = resource
            return httpx.Response(200, json={"resourceType": "Bundle"})
        if parent == "Task":
            if not self.up["openelis"]:
                return httpx.Response(self.status)
            if req.method == "PUT":
                if req.headers["If-Match"] != f'W/"{self.tasks[kind]["meta"]["versionId"]}"':
                    return httpx.Response(412)
                self.tasks[kind] = json.loads(req.content)
            return httpx.Response(200, json=self.tasks[kind]) if kind in self.tasks \
                else httpx.Response(404)
        if kind == "Task":
            return self._bundle(*(t for t in self.tasks.values()
                                  if t["status"] == req.url.params["status"]
                                  and t["owner"]["reference"] == req.url.params["owner"]))
        stored = [p for p in self.oe_patients if p["id"] not in self.not_in_store]
        by_id = {"Patient": stored, "DiagnosticReport": self.oe_reports.values(),
                 "Specimen": self.specimens}
        if parent in by_id:
            one = [r for r in by_id[parent] if r["id"] == kind]
            return httpx.Response(200, json=one[0]) if one else httpx.Response(404)
        if kind == "Patient" and "_id" in req.url.params:
            return self._bundle(*(p for p in stored if p["id"] == req.url.params["_id"]))
        if kind == "Patient":
            system, value = req.url.params["identifier"].split("|")
            return self._bundle(*(p for p in stored
                                  if {"system": system, "value": value} in p["identifier"]))
        if kind == "DiagnosticReport" or "reports-of" in req.url.params.get("_getpages", ""):
            about = req.url.params.get("patient") or req.url.params["_getpages"].split(":")[1]
            start = int(req.url.params.get("_getpagesoffset", 0))
            found = [r for r in self.oe_reports.values() if r["subject"]["reference"].endswith(f"/{about}")]
            following = httpx.QueryParams(_getpages=f"reports-of:{about}", _getpagesoffset=start + 200)
            return httpx.Response(200, json={
                "entry": [{"resource": r} for r in found[start:start + 200]],
                "link": [{"relation": "next", "url": f"http://localhost/oe-fhir-store/fhir?{following}"}]
                if found[start + 200:] else []})
        return self._search_results(req)       # "fhir" is the next page of a search

    # Odoo's XML-RPC proxy
    def authenticate(self, *_):
        if not self.up["odoo"]:
            raise ConnectionRefusedError("odoo refused")
        return 2

    def execute_kw(self, _db, _uid, _pw, model, method, args):
        if method == "search":
            same = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b}
            return [i for i, p in self.partners.items()
                    if all(same[op](p[field], value) for field, op, value in args[0])]
        self.writes.append(f"odoo:{model}")
        if method == "write":
            for i in args[0]:
                self.partners[i] |= args[1]
            return True
        self.partners[len(self.partners) + 1] = args[0]
        return len(self.partners)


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
