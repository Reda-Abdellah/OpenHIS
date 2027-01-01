"""
Scenario 9 — Patient-Portal Card End-to-End

Mirrors SCENARIO 9 in docs/verification_and_validation/v-and-v-scenario.md.

Walks every layer the operator and the patient touch when they click the
"Patient Portal" card on the platform landing page:

  ✅ S9.1 — landing page surfaces the Patient Portal card
  ✅ S9.2 — /patient-portal/ SPA loads and is the right HTML shell
  ✅ S9.3 — /patient-portal/api/health returns ok + service identity
  ✅ S9.4 — /api/auth/login validation: missing fields → 400
  ✅ S9.5 — /api/auth/login with bad credentials → 401 (fail-closed)
  ✅ S9.6 — /api/me with no Bearer token → 401 (fail-closed)
  ✅ S9.7 — /api/auth/validate with no Bearer token → 401
  ✅ S9.8 — /api/auth/logout is idempotent (200 with empty / unknown token)
  ✅ S9.10 — repeated wrong birth dates on one MRN → 429 + Retry-After
  ✅ S9.11 — a patient reads their lab results and corrected imaging report,
            and nobody else's
  ✅ S9.9 — full session of an OpenMRS patient, with an appointment given by the staff

The card is the *only* entrypoint a patient ever uses — if the landing
HTML, the SPA shell, the health probe, or any of the auth surfaces
silently regress, every patient session breaks at once. This scenario is
the regression net for that path.
"""
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from . import test_s04_sso_rbac as sso
from .conftest import PORTAL, new_openmrs_patient

browser = sso.browser


pytestmark = pytest.mark.e2e


CARD_HREF      = "/patient-portal/"
CARD_LABEL     = "Patient Portal"
SPA_TITLE      = "Patient Portal"
SERVICE_NAME   = "patient-portal"


class TestS9_PatientPortalDiscovery:
    """Operator perspective: the card is visible on the landing page and the
    SPA it links to actually serves HTML."""

    def test_s9_1_landing_card_present(self, http):
        r = http.get("/")
        assert r.status_code == 200, r.text
        # Card href + visible label must both appear so the test fails if the
        # link is renamed *or* the human-readable label drifts away from the
        # routing.
        assert CARD_HREF in r.text, "patient-portal card href missing from landing page"
        assert CARD_LABEL in r.text, "patient-portal card label missing from landing page"

    def test_s9_2_spa_loads(self, http):
        r = http.get(CARD_HREF)
        assert r.status_code == 200, r.text
        # Loose check — the SPA shell must at minimum carry its title and the
        # login wrapper class the JS bootstraps against.
        assert SPA_TITLE in r.text
        assert "login-wrap" in r.text or "portal-wrap" in r.text


class TestS9_PatientPortalHealth:
    """The portal exposes its own /api/health that reports DB-backed metrics
    (active sessions). It must respond without
    auth — portal users are not Keycloak principals."""

    def test_s9_3_health_reports_service_identity(self, portal_api):
        r = portal_api.get("/health")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"]  == "ok"
        assert body["service"] == SERVICE_NAME
        # Read by the dashboard — must always be an int, never null.
        assert isinstance(body.get("active_sessions"), int)


class TestS9_PatientPortalAuthSurface:
    """Login validation + fail-closed behaviour on the portal-private routes."""

    def test_s9_4_login_requires_mrn_and_birthdate(self, portal_api):
        r = portal_api.post("/auth/login", json={})
        assert r.status_code == 400

        r = portal_api.post("/auth/login", json={"mrn": "X"})
        assert r.status_code == 400

        r = portal_api.post("/auth/login", json={"birthdate": "1990-01-01"})
        assert r.status_code == 400

    def test_s9_5_login_rejects_unknown_credentials(self, portal_api):
        r = portal_api.post("/auth/login", json={
            # Unique per run: failures are counted per MRN (S9.10).
            "mrn":       f"DOES-NOT-EXIST-E2E-{uuid.uuid4().hex[:8]}",
            "birthdate": "1900-01-01",
        })
        # 401 = looked up cleanly and rejected.
        # 503 = OpenMRS unreachable — also acceptable as a fail-closed signal.
        assert r.status_code in (401, 503), r.text

    def test_s9_6_me_without_token_is_401(self, portal_api):
        r = portal_api.get("/me")
        assert r.status_code == 401
        assert r.headers.get("www-authenticate", "").lower().startswith("bearer")

    def test_s9_7_validate_without_token_is_401(self, portal_api):
        r = portal_api.get("/auth/validate")
        assert r.status_code == 401

    def test_s9_8_logout_is_idempotent(self, portal_api):
        # Empty body — must not 500.
        r = portal_api.post("/auth/logout", json={})
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # Unknown token — must not 500 either.
        r = portal_api.post("/auth/logout", json={"token": "not-a-real-session"})
        assert r.status_code == 200

    def test_s9_10_repeated_failures_are_limited(self, portal_api):
        creds = {"mrn": f"E2E-LIMIT-{uuid.uuid4().hex[:8]}", "birthdate": "1900-01-01"}
        answers = [portal_api.post("/auth/login", json=creds) for _ in range(6)]
        if any(r.status_code == 503 for r in answers):
            pytest.skip("OpenMRS unreachable from the portal: sign-ins are not counted")
        assert [r.status_code for r in answers] == [401] * 5 + [429]
        assert int(answers[-1].headers["retry-after"]) > 0


class TestS9_PatientPortalRecord:
    """DEF-043 — lab results and imaging, read through the integration-hub.

    A 503 here on a site installed before this fix usually means that the
    account service-account-patient-portal-sa lacks the realm role
    patient-context (see the defect report).
    """

    BIRTH = "1985-05-05"

    def _new_patient(self, hub_client_secret: str) -> tuple[str, str]:
        """Create a patient in OpenMRS as S2.6 does. Returns (OpenMRS id, MRN)."""
        tok = httpx.post(
            f"{PORTAL}/keycloak/realms/openhis/protocol/openid-connect/token",
            data={"grant_type": "client_credentials",
                  "client_id": "integration-hub-sa", "client_secret": hub_client_secret},
            timeout=10,
        )
        if tok.status_code != 200:
            pytest.skip("cannot mint integration-hub-sa token (non-dev secret?)")
        alpha = "0123456789ACDEFGHJKLMNPRTUVWXY"      # LuhnMod30 check digit
        base = "E2" + "".join(alpha[b % 30] for b in uuid.uuid4().bytes[:8])
        total = 0
        for i, ch in enumerate(reversed(base)):
            v = alpha.index(ch) * (2 if i % 2 == 0 else 1)
            total += v // 30 + v % 30
        mrn = base + alpha[-total % 30]
        r = httpx.post(
            f"{PORTAL}/openmrs/ws/fhir2/R4/Patient",
            headers={"Authorization": f"Bearer {tok.json()['access_token']}",
                     "Content-Type": "application/fhir+json"},
            json={"resourceType": "Patient", "gender": "female", "birthDate": self.BIRTH,
                  "name": [{"family": "Probe", "given": ["Portal"]}],     # OpenELIS: no digit
                  "identifier": [{"use": "official", "type": {"text": "OpenMRS ID"},
                                  "value": mrn}]},
            timeout=60,
        )
        assert r.status_code == 201, f"OpenMRS patient seed failed: {r.status_code} {r.text[:200]}"
        return r.json()["id"], mrn

    def _openelis_id(self, hub_api, store: str, openmrs_id: str) -> str:
        """Wait until the hub has sent the patient to OpenELIS with the link."""
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
            r = httpx.get(
                f"{store}/Patient", timeout=15, headers={"Cache-Control": "no-cache"},
                params={"identifier": f"http://openelis-global.org/pat_stNumber|{openmrs_id}"})
            found = [e["resource"]["id"] for e in r.json().get("entry", [])]
            if found:
                assert len(found) == 1, f"several OpenELIS records for one patient: {found}"
                return found[0]
        pytest.fail(f"OpenMRS patient {openmrs_id} did not reach OpenELIS within 90s")

    def _put(self, store: str, resource: dict) -> None:
        r = httpx.put(f"{store}/{resource['resourceType']}/{resource['id']}",
                      json=resource, headers={"Content-Type": "application/fhir+json"}, timeout=15)
        assert r.status_code in (200, 201), f"store seed failed: {r.status_code} {r.text[:200]}"

    def test_s9_11_patient_reads_own_results_and_imaging(
            self, portal_api, hub_api, ris_api, stack_secret, openelis_store):
        secret = stack_secret("INTEGRATION_HUB_KC_CLIENT_SECRET", "integration-hub-sa-secret")
        owner, other = (self._new_patient(secret) for _ in range(2))
        oe_id = self._openelis_id(hub_api, openelis_store, owner[0])
        self._openelis_id(hub_api, openelis_store, other[0])

        def read(patient: tuple[str, str], what: str) -> list:
            login = portal_api.post("/auth/login",
                                    json={"mrn": patient[1], "birthdate": self.BIRTH})
            assert login.status_code == 200, login.text
            r = portal_api.get(f"/me/{what}", timeout=60, headers={
                "Authorization": f"Bearer {login.json()['token']}"})
            assert r.status_code == 200, f"/me/{what}: {r.status_code} {r.text[:200]}"
            return r.json()

        assert read(owner, "results") == [] and read(owner, "imaging") == []

        # What OpenELIS writes to the store once a result is validated.
        subject = {"reference": f"Patient/{oe_id}"}
        code = {"coding": [{"system": "http://loinc.org", "code": "718-7",
                            "display": "Hemoglobin"}]}
        obs_id, dr_id = str(uuid.uuid4()), str(uuid.uuid4())
        self._put(openelis_store, {"resourceType": "Observation", "id": obs_id, "status": "final",
                   "code": code, "subject": subject, "issued": "2026-01-15T10:00:00Z"})
        self._put(openelis_store, {"resourceType": "DiagnosticReport", "id": dr_id, "status": "final",
                   "code": code, "subject": subject,
                   "result": [{"reference": f"Observation/{obs_id}"}]})
        try:
            [result] = read(owner, "results")
            assert (result["id"], result["code"], result["status"]) == (
                dr_id, "Hemoglobin", "final")
            assert result["issued"].startswith("2026-01-15")
            assert read(other, "results") == []
        finally:
            httpx.delete(f"{openelis_store}/DiagnosticReport/{dr_id}", timeout=15)

        def created(path: str, body: dict) -> dict:
            r = ris_api.post(path, json=body)
            assert r.status_code == 201, f"RIS {path}: {r.status_code} {r.text[:200]}"
            return r.json()

        ris_patient = created("/patients", {"mrn": owner[1], "patient_name": "Portal Probe"})
        order = created("/orders", {"patient_id": ris_patient["id"], "modality": "CT"})
        report = created("/reports", {"order_id": order["id"], "status": "FINAL",
                                      "impression": "No fracture."})
        ris_api.post(f"/reports/{report['id']}/addendum",
                     json={"text": "Small fracture."}).raise_for_status()

        [study] = read(owner, "imaging")
        assert (study["id"], study["report"]["status"]) == (order["id"], "ADDENDUM")
        assert "No fracture." in study["report"]["impression"]
        assert "Small fracture." in study["report"]["impression"]
        assert read(other, "imaging") == []

        events = hub_api.get("/audit", params={"limit": 200}).json()["events"]
        assert {e["direction"] for e in events
                if (e["event_type"], e["resource_id"]) == ("context_read", owner[0])
                } == {"oe→hub", "ris→hub"}

    def test_s9_12_the_record_of_a_patient_merged_in_openmrs(
            self, portal_api, hub_api, ris_api, openelis_store, openmrs_patient,
            place_openmrs_order, browser):
        """DEF-129: the results filed under the record that is gone were missing."""
        gone, kept = openmrs_patient, new_openmrs_patient()
        place_openmrs_order("12AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")       # a chest X-ray
        gone_in_openelis = self._openelis_id(hub_api, openelis_store, gone["uuid"])
        self._openelis_id(hub_api, openelis_store, kept["uuid"])
        report = str(uuid.uuid4())
        self._put(openelis_store, {
            "resourceType": "DiagnosticReport", "id": report, "status": "final",
            "subject": {"reference": f"Patient/{gone_in_openelis}"}, "code": {"text": "Hemoglobin"}})
        deadline = time.monotonic() + 60
        while not (exams := ris_api.get("/orders", params={"mrn": gone["mrn"]}).json()):
            assert time.monotonic() < deadline, "no order in the RIS"
            time.sleep(3)
        ris_api.post("/reports", json={"order_id": exams[0]["id"], "status": "FINAL",
                                       "impression": "No fracture."}).raise_for_status()

        def read(what: str) -> list[str]:
            login = portal_api.post("/auth/login", json={"mrn": kept["mrn"], "birthdate": "1985-03-05"})
            assert login.status_code == 200, login.text
            r = portal_api.get(f"/me/{what}", timeout=60, headers={
                "Authorization": f"Bearer {login.json()['token']}"})
            assert r.status_code == 200, f"/me/{what}: {r.status_code} {r.text[:200]}"
            return [x["id"] for x in r.json()]

        try:
            assert (read("results"), read("imaging")) == ([], [])
            sso.merge_in_openmrs(browser, kept, gone)
            assert (read("results"), read("imaging")) == ([report], [exams[0]["id"]])

            # The staff tidies up: nothing in OpenMRS links the two records any more.
            page = f"{PORTAL}/openmrs/ws/rest/v1/patient/{kept['uuid']}"
            [old] = [i["uuid"] for i in httpx.get(page, headers=kept["headers"], timeout=30, params={
                "v": "custom:(identifiers:(uuid,identifier))"}).json()["identifiers"] if i["identifier"] == gone["mrn"]]
            httpx.delete(f"{page}/identifier/{old}", headers=kept["headers"], timeout=30).raise_for_status()
            assert (read("results"), read("imaging")) == ([report], [exams[0]["id"]])
        finally:
            httpx.delete(f"{openelis_store}/DiagnosticReport/{report}", timeout=15)


class TestS9_PatientSession:

    def test_s9_9_full_session_flow(self, portal_api, openmrs_patient):
        login = portal_api.post("/auth/login", json={
            "mrn": openmrs_patient["mrn"], "birthdate": "1985-03-05"})
        assert login.status_code == 200, login.text
        token = login.json()["token"]
        hdrs = {"Authorization": f"Bearer {token}"}

        me = portal_api.get("/me", headers=hdrs)
        assert me.status_code == 200, me.text
        assert me.json()["mrn"] == openmrs_patient["mrn"]
        # Every section answers: a 503 would mean OpenMRS refuses the portal (DEF-042).
        for section in ("appointments", "diagnoses", "allergies"):
            r = portal_api.get(f"/me/{section}", headers=hdrs)
            assert r.status_code == 200, (section, r.text)

        # DEF-110: what the staff writes in the appointment book, and nothing else.
        assert portal_api.get("/me/appointments", headers=hdrs).json() == []
        rest = f"{PORTAL}/openmrs/ws/rest/v1"
        staff = {"Authorization": openmrs_patient["headers"]["Authorization"]}
        [service, *_] = httpx.get(f"{rest}/appointmentService/all/default", headers=staff, timeout=30).json()
        start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=3)
        httpx.post(f"{rest}/appointment", headers=staff, timeout=30, json={
            "patientUuid": openmrs_patient["uuid"], "serviceUuid": service["uuid"],
            "startDateTime": start.isoformat(), "endDateTime": (start + timedelta(minutes=30)).isoformat(),
            "appointmentKind": "Scheduled", "comments": "E2E, for the staff"}).raise_for_status()
        shown = portal_api.get("/me/appointments", headers=hdrs)
        assert [(a["date"], a["service"], a["status"]) for a in shown.json()] == [
            (start.isoformat(), service["name"], "Scheduled")]
        assert "for the staff" not in shown.text
        summary = portal_api.get("/me/summary", headers=hdrs).json()
        assert summary["upcoming_appointments"] == 1
        assert summary["next_appointment"] == {"date": start.isoformat(), "service": service["name"]}

        out = portal_api.post("/auth/logout", headers=hdrs, json={"token": token})
        assert out.status_code == 200
        assert portal_api.get("/me", headers=hdrs).status_code == 401
