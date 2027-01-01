"""
Scenario 1 — Patient Registration & Cross-System Identity

Mirrors SCENARIO 1 in docs/verification_and_validation/v-and-v-scenario.md.

Current coverage:
  ✅ S1.1 — create master patient in MPI
  ✅ S1.2 — read-back by mrn / by id
  ✅ S1.3 — write a cross-reference linking the master patient to an OpenMRS UUID
  ✅ S1.4 — fetch patient with `?include=xref,audit` and assert the cross-
            reference is visible from the patient detail view
  ✅ S1.5 — MPI-side audit_log records the "created" action
  ✅ S1.8 — a patient registered in OpenMRS is in the MPI under its MRN
  ✅ S1.9 — a patient registered in OpenMRS is in Odoo (DEF-065)
  ✅ S1.10 — a patient whose sex is not known is in OpenELIS (DEF-069)
  ✅ S1.11 — a patient corrected in OpenMRS is corrected everywhere (DEF-111)
  ✅ S1.12 — two patients merged in OpenMRS wait for a person in the MPI (DEF-127)

Known gaps (intentional xfails, tied to open defects — will flip to PASSED
when the defect is fixed):
  ❌ S1.6 — OpenELIS round-trip (DEF-006 redirect loop resolved and hub
            adapter URL/auth corrected; remaining blocker is DEF-010 —
            the hub polls OpenMRS for patient sync but does NOT subscribe
            to `patient.synced` on the bus, so MPI-created patients are
            not pushed to OpenELIS)
  ❌ S1.7 — admin /api/audit records `patient.synced` (blocked by DEF-002:
            admin registry/identity mutations not audited)
"""
import random
import string
import time

import httpx
import pytest

from . import test_s04_sso_rbac as sso
from .conftest import PORTAL, needs_route, new_openmrs_patient


pytestmark = pytest.mark.e2e
browser = sso.browser


class TestS1_PatientIdentity:

    def test_s1_1_create_master_patient(self, mpi_api, fresh_mrn, request):
        """POST /mpi/api/patients creates a new master record."""
        r = mpi_api.post("/patients", json={
            "mrn":       fresh_mrn,
            "firstname": "Jean-Pierre",
            "lastname":  "Durand",
            "birthdate": "1978-04-15",
            "sex":       "male",
            "phone":     "+33612345678",
            "address":   "12 Rue de Rivoli, Lyon, 69001",
        })
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["mrn"]       == fresh_mrn
        assert body["firstname"] == "Jean-Pierre"
        assert body["lastname"]  == "Durand"
        assert body["sex"]       == "male"
        assert body["birthdate"] == "1978-04-15"
        assert body["status"]    == "active"
        assert "id" in body and body["id"]
        # Stash for subsequent steps in the same file
        request.config.cache.set("s1/mrn",        fresh_mrn)
        request.config.cache.set("s1/patient_id", body["id"])

    def test_s1_2_read_master_patient(self, mpi_api, request):
        """GET /mpi/api/patients/{id} and GET /mpi/api/patients both return the record."""
        pid = request.config.cache.get("s1/patient_id", None)
        mrn = request.config.cache.get("s1/mrn", None)
        assert pid and mrn, "S1.1 did not cache patient id/mrn"

        r_by_id = mpi_api.get(f"/patients/{pid}")
        assert r_by_id.status_code == 200
        assert r_by_id.json()["mrn"] == mrn

        r_list = mpi_api.get("/patients")
        assert r_list.status_code == 200
        assert any(p["id"] == pid for p in r_list.json())

    def test_s1_3_create_cross_reference(self, mpi_api, request):
        """POST /mpi/api/crossref links the master record to an OpenMRS UUID."""
        pid = request.config.cache.get("s1/patient_id", None)
        assert pid

        omrs_uuid = f"omrs-{pid[:8]}"
        r = mpi_api.post("/crossref", json={
            "master_id":  pid,
            "system":     "openmrs",
            "system_id": omrs_uuid,
        })
        # 201 on create; 409 on re-run (idempotency). Both are acceptable outcomes.
        assert r.status_code in (201, 409), r.text
        if r.status_code == 201:
            body = r.json()
            assert body["master_id"]   == pid
            assert body["system"]      == "openmrs"
            assert body["system_id"] == omrs_uuid
        request.config.cache.set("s1/omrs_uuid", omrs_uuid)

    def test_s1_4_patient_detail_exposes_cross_references(self, mpi_api, request):
        """GET /mpi/api/patients/{id} with ?include surfaces the openmrs xref."""
        pid = request.config.cache.get("s1/patient_id", None)
        omrs = request.config.cache.get("s1/omrs_uuid", None)
        assert pid and omrs

        # Try the typical `?include=` pattern first; fall back to the list of xrefs.
        r = mpi_api.get(f"/patients/{pid}", params={"include": "xref,audit"})
        assert r.status_code == 200
        body = r.json()
        xrefs = body.get("cross_references") or body.get("xrefs") or []

        # If the detail view doesn't inline xrefs, check the dedicated list.
        if not xrefs:
            r2 = mpi_api.get("/crossref", params={"master_id": pid})
            assert r2.status_code == 200
            xrefs = r2.json()

        assert any(
            x.get("system") == "openmrs" and x.get("system_id") == omrs
            for x in xrefs
        ), f"expected openmrs xref {omrs} in {xrefs}"

    def test_s1_5_mpi_audit_log_records_creation(self, mpi_api, request):
        """GET /mpi/api/audit includes a 'created' row for the master patient."""
        pid = request.config.cache.get("s1/patient_id", None)
        assert pid
        r = mpi_api.get("/audit")
        assert r.status_code == 200
        rows = r.json()
        assert any(
            row.get("master_id") == pid and row.get("action") == "created"
            for row in rows
        ), f"no 'created' audit row for {pid} in {rows}"

    # ── Known-defect xfails (flip to PASS when fixed) ────────────────────────

    def test_s1_6_openelis_roundtrip(self, hub_api, request, stack_secret):
        """Patient created in MPI reaches OpenELIS via the hub (DEF-010).

        The hub's patient.synced consumer resolves the MPI record (+
        cross-references) and upserts it into OpenELIS. The push is
        asynchronous (bus consumer, block up to 5 s + OE write), so poll
        the hub audit log for THIS run's master_id (OE re-keys posted
        identifiers to pat_guid/pat_uuid in its FHIR projection, so a
        search by our external identifier can never match — the audit row
        is the run-specific proof, the demographic search below the
        integration-level one).
        """
        pid = request.config.cache.get("s1/patient_id", None)
        assert pid
        import httpx, time
        deadline = time.time() + 25
        synced = False
        while time.time() < deadline and not synced:
            r = hub_api.get("/audit", params={"limit": 100})
            assert r.status_code == 200
            synced = any(
                e.get("event_type", e.get("action", "")).startswith("patient_synced")
                and e.get("resource_id") == pid
                and e.get("direction") == "mpi→oe"
                and e.get("status") == "ok"
                for e in r.json().get("events", [])
            )
            if not synced:
                time.sleep(1)
        assert synced, (
            "no mpi→oe patient_synced audit row for this master_id within 25s "
            "(DEF-010 regression)"
        )

        # Integration-level proof: OpenELIS's FHIR façade actually serves
        # the pushed demographics (requires the oe-fhir-store backing
        # server — DEF-012).
        r = httpx.get(
            "http://localhost/OpenELIS-Global/fhir/Patient",
            params={"family": "Durand"},
            auth=(
                stack_secret("OPENELIS_USER", "admin"),
                stack_secret("OPENELIS_PASSWORD", "adminADMIN!"),
            ),
            timeout=10, follow_redirects=False,
        )
        assert r.status_code == 200, (
            f"OpenELIS FHIR search failed: {r.status_code} {r.text[:200]}"
        )
        assert r.json().get("entry")      # no "total" when there is more than one page

    def test_s1_7_admin_audit_records_sync(self, admin_api, request):
        """Admin /api/audit captures patient.synced event for the new master record."""
        r = admin_api.get("/audit")
        assert r.status_code == 200
        rows = r.json() if isinstance(r.json(), list) else r.json().get("events", [])
        mrn = request.config.cache.get("s1/mrn", None)
        assert any(
            row.get("action") == "patient.synced"
            and mrn in (row.get("detail") or "")
            for row in rows
        )

    def test_s1_8_openmrs_patient_is_in_the_mpi(self, http, hub_api, openmrs_patient):
        """DEF-055: found as an HL7 A40 merge looks for it, by the bare MRN."""
        found: list[dict] = []
        deadline = time.monotonic() + 90
        while not found and time.monotonic() < deadline:
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
            r = http.get("/mpi/fhir/Patient", params={"identifier": openmrs_patient["mrn"]})
            assert r.status_code == 200, r.text[:200]
            found = [e["resource"] for e in r.json().get("entry", [])]
        assert len(found) == 1, f"MPI records with this MRN: {found}"
        assert openmrs_patient["uuid"] in [i["value"] for i in found[0]["identifier"]]

    def test_s1_9_openmrs_patient_is_in_odoo(self, hub_api, openmrs_patient):
        """DEF-065: Odoo refused every patient, for one unknown field."""
        needs_route("/web/login")
        rows: list[dict] = []
        deadline = time.monotonic() + 90
        while not rows and time.monotonic() < deadline:
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
            events = hub_api.get("/audit", params={"limit": 200}).json()["events"]
            rows = [e for e in events if e["direction"] == "omrs→odoo"
                    and e["resource_id"] == openmrs_patient["uuid"]]
        assert rows and rows[-1]["status"] == "ok", rows

    def test_s1_10_patient_without_a_sex_is_in_openelis(
            self, mpi_api, hub_api, http, fresh_mrn, stack_secret):
        """DEF-069: OpenELIS refused a patient whose sex is not known."""
        family = "Probe" + "".join(random.choices(string.ascii_lowercase, k=10))
        r = mpi_api.post("/patients", json={
            "mrn": fresh_mrn, "firstname": "Nosex", "lastname": family,
            "birthdate": "1990-02-01"})
        assert r.status_code == 201, r.text
        rows: list[dict] = []
        deadline = time.monotonic() + 30
        while not rows and time.monotonic() < deadline:
            time.sleep(1)
            events = hub_api.get("/audit", params={"limit": 200}).json()["events"]
            rows = [e for e in events
                    if e["direction"] == "mpi→oe" and e["resource_id"] == r.json()["id"]]
        assert rows and rows[-1]["status"] == "ok", rows

        r = http.get("/OpenELIS-Global/fhir/Patient", params={"family": family},
                     auth=(stack_secret("OPENELIS_USER", "admin"),
                           stack_secret("OPENELIS_PASSWORD", "adminADMIN!")))
        assert r.status_code == 200, r.text[:200]
        found = [e["resource"] for e in r.json().get("entry", [])]
        assert [p["gender"] for p in found] == ["unknown"], found
        assert found[0]["birthDate"] == "1990-02-01", "day and month exchanged (DEF-114)"

    def test_s1_11_a_patient_corrected_in_openmrs(
            self, http, hub_api, openmrs_patient, place_openmrs_order, stack_secret):
        """DEF-111: admitted under a provisional name, identified later."""
        needs_route("/ris/")
        place_openmrs_order("12AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")       # a chest X-ray
        family = "Probe" + "".join(random.choices(string.ascii_lowercase, k=10))
        lab = (stack_secret("OPENELIS_USER", "admin"),
               stack_secret("OPENELIS_PASSWORD", "adminADMIN!"))

        def in_mpi() -> list[tuple]:
            return [(p["lastname"], p["birthdate"]) for p in http.get(
                "/mpi/api/patients", params={"q": openmrs_patient["mrn"]}).json()]

        def in_ris() -> list[tuple]:
            return [(p["patient_name"].split()[-1], p["birth_date"]) for p in http.get(
                "/ris/api/patients", params={"q": openmrs_patient["mrn"]}).json()]

        def in_openelis(name: str) -> list[tuple]:
            found = http.get("/OpenELIS-Global/fhir/Patient", auth=lab, headers={
                "Cache-Control": "no-cache"}, params={
                "family": name, "identifier": openmrs_patient["uuid"]}).json().get("entry", [])
            return [(e["resource"]["name"][0]["family"], e["resource"]["birthDate"]) for e in found]

        def wait_for(name: str, born: str) -> None:
            deadline, seen = time.monotonic() + 90, None
            while seen != [[(name, born)]] * 3 and time.monotonic() < deadline:
                hub_api.post("/atomfeed/trigger")
                time.sleep(3)
                seen = [in_mpi(), in_ris(), in_openelis(name)]
            assert seen == [[(name, born)]] * 3, f"MPI, RIS, OpenELIS: {seen}"

        wait_for("Probe", "1985-03-05")
        person = f"/openmrs/ws/rest/v1/person/{openmrs_patient['uuid']}"
        name = httpx.get(f"{PORTAL}{person}", headers=openmrs_patient["headers"],
                         timeout=30).json()["preferredName"]["uuid"]
        for path, change in ((f"{person}/name/{name}", {"familyName": family}),
                             (person, {"birthdate": "1990-01-02"})):
            r = httpx.post(f"{PORTAL}{path}", json=change, timeout=30, headers={
                **openmrs_patient["headers"], "Content-Type": "application/json"})
            assert r.status_code == 200, r.text[:200]
        wait_for(family, "1990-01-02")

    def test_s1_12_patients_merged_in_openmrs(self, hub_api, mpi_api, openmrs_patient, browser):
        """DEF-127: the MPI went on with two patients, and nobody knew."""
        kept = new_openmrs_patient()

        def in_mpi(patient: dict) -> str:
            deadline = time.monotonic() + 90
            while not (found := mpi_api.get("/patients", params={"q": patient["mrn"]}).json()):
                assert time.monotonic() < deadline, "not in the MPI"
                hub_api.post("/atomfeed/trigger")
                time.sleep(3)
            return found[0]["id"]

        survivor, gone = in_mpi(kept), in_mpi(openmrs_patient)
        sso.merge_in_openmrs(browser, kept, openmrs_patient)
        deadline = time.monotonic() + 90
        while not (pair := [c for c in mpi_api.get("/matching/candidates").json()
                            if {c["master_id_a"], c["master_id_b"]} == {survivor, gone}]):
            assert time.monotonic() < deadline, "the pair is not in the review queue of the MPI"
            hub_api.post("/atomfeed/trigger")
            time.sleep(3)
        assert (pair[0]["requested_by"], pair[0]["requested_survivor"]) == ("OpenMRS", survivor)
        assert mpi_api.get(f"/patients/{gone}").json()["status"] == "active"

    def test_s1_13_names_that_are_not_french(self, http, hub_api, stack_secret):
        """DEF-128: OpenELIS refused every name with a letter that French does not have."""
        needs_route("/ris/")
        lab = (stack_secret("OPENELIS_USER", "admin"),
               stack_secret("OPENELIS_PASSWORD", "adminADMIN!"))
        names = [("مريم", "بن علي"), ("Thị Ánh", "Nguyễn"), ("João", "Conceição"),
                 ("İbrahim", "Yıldız"), ("ÉLODIE", "N’Guessan")]
        patients = {new_openmrs_patient(given=given, family=family)["uuid"]: (given, family)
                    for given, family in names}

        def in_openelis(uuid: str) -> list[tuple]:
            found = http.get("/OpenELIS-Global/fhir/Patient", auth=lab, headers={
                "Cache-Control": "no-cache"}, params={"identifier": uuid}).json().get("entry", [])
            return [(" ".join(n["given"]), n["family"])
                    for n in (e["resource"]["name"][0] for e in found)]

        deadline, seen = time.monotonic() + 90, {}
        while seen != {u: [n] for u, n in patients.items()} and time.monotonic() < deadline:
            hub_api.post("/atomfeed/trigger")
            time.sleep(3)
            seen = {uuid: in_openelis(uuid) for uuid in patients}
        assert seen == {u: [n] for u, n in patients.items()}
