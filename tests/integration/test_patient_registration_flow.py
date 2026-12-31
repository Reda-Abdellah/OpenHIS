"""
Integration: patient registration cross-service flow.

Flow (new architecture):
  OpenMRS FHIR Patient exists
    → Integration Hub polls /Patient?_sort=-_lastUpdated
      → Hub calls OpenELIS FHIR upsert_patient
        → Patient synced bidirectionally

These tests verify:
  1. Hub worker calls OpenELIS with correct FHIR Patient payload
  2. Hub worker deduplicates synced patients
  3. RIS accepts patients upserted from the OpenMRS sync worker
"""
import json
import os

import respx
import httpx

OMRS = "http://openmrs-int-test:9997"
OE   = "http://openelis-int-test:9997"

OMRS_FHIR = f"{OMRS}/openmrs/ws/fhir2/R4"
OE_FHIR   = f"{OE}/OpenELIS-Global/fhir"

FHIR_PATIENT = {
    "resourceType": "Patient",
    "id": "omrs-uuid-001",
    "identifier": [{"system": "http://openhis.local/mrn", "value": "INT001"}],
    "name": [{"family": "Wonder", "given": ["Alice"]}],
    "gender": "female",
    "birthDate": "1990-01-01",
}

FHIR_PATIENT_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [{"resource": FHIR_PATIENT}],
}


# ── Hub patient sync unit tests ──────────────────────────────────────────────

class TestHubPatientSync:
    """Verify integration-hub service endpoints and sync behaviour."""

    def test_hub_health_ok(self, hub_client):
        with respx.mock:
            r = hub_client.get("/api/health")
        assert r.status_code == 200

    def test_feed_status_has_all_counters(self, hub_client):
        r = hub_client.get("/api/atomfeed/status")
        j = r.json()
        for key in ("patients_synced", "orders_synced", "reports_synced", "errors"):
            assert key in j, f"Missing key: {key}"

    def test_manual_trigger_accepted(self, hub_client):
        with respx.mock:
            r = hub_client.post("/api/atomfeed/trigger")
        assert r.status_code == 200
        assert r.json()["status"] == "triggered"

    def test_hub_syncs_patient_to_openelis(self, hub_client):
        """
        A manual sync reads the patient from OpenMRS and creates it in
        OpenELIS with the same FHIR payload, plus its OpenMRS id (DEF-043) and
        its hospital number (DEF-086).
        """
        captured = {}

        def capture_create(req):
            captured["body"] = json.loads(req.content)
            return httpx.Response(201, json={**FHIR_PATIENT, "id": "oe-uuid-001"})

        with respx.mock(assert_all_called=False) as hub_http:
            hub_http.post(os.environ["KEYCLOAK_TOKEN_URL"]).mock(
                return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 300})
            )
            # OpenMRS returns one patient
            hub_http.get(f"{OMRS_FHIR}/Patient").mock(
                return_value=httpx.Response(200, json=FHIR_PATIENT_BUNDLE)
            )
            # OpenELIS: search returns empty (not found), then create succeeds
            hub_http.get(f"{OE_FHIR}/Patient").mock(
                return_value=httpx.Response(200, json={"entry": []})
            )
            hub_http.get(f"{OE}/OpenELIS-Global/rest/patient-search-results").mock(
                return_value=httpx.Response(200, json={"patientSearchResults": []})
            )
            hub_http.post(f"{OE_FHIR}/Patient").mock(side_effect=capture_create)
            # Its FHIR store has it a moment later (DEF-115)
            hub_http.get("http://oe-fhir-store:8080/fhir/Patient", params={"_id": "oe-uuid-001"}
                         ).mock(return_value=httpx.Response(200, json=FHIR_PATIENT_BUNDLE))
            hub_http.route().mock(return_value=httpx.Response(200, json={"entry": []}))

            # The test client returns once the background cycle is over.
            hub_client.post("/api/atomfeed/trigger")

        link = {"system": "http://openelis-global.org/pat_stNumber", "value": "omrs-uuid-001"}
        number = {"system": "http://openelis-global.org/pat_subjectNumber", "value": "INT001"}
        assert captured["body"] == {
            **FHIR_PATIENT, "identifier": [*FHIR_PATIENT["identifier"], link, number]}


# ── RIS patient upsert from OpenMRS sync ────────────────────────────────────

class TestRISAcceptsPatientFromOpenMRS:
    """RIS /api/patients/from-ehr upsert endpoint still works."""

    def test_ris_creates_patient_from_upsert(self, ris_client):
        r = ris_client.post("/api/patients/from-ehr", json={
            "ehr_id": "omrs-uuid-001", "mrn": "INT001",
            "patient_name": "Wonder, Alice",
            "birth_date": "1990-01-01", "sex": "F",
        })
        assert r.status_code == 200
        assert r.json()["action"] == "created"

    def test_ris_updates_existing_patient(self, ris_client):
        ris_client.post("/api/patients/from-ehr", json={
            "ehr_id": "omrs-uuid-001", "mrn": "INT001",
            "patient_name": "Wonder, Alice",
        })
        r = ris_client.post("/api/patients/from-ehr", json={
            "ehr_id": "omrs-uuid-001", "mrn": "INT001",
            "patient_name": "Wonderland, Alice",
        })
        assert r.status_code == 200
        assert r.json()["action"] == "updated"

    def test_ris_patient_searchable_after_upsert(self, ris_client):
        ris_client.post("/api/patients/from-ehr", json={
            "ehr_id": "omrs-uuid-002", "mrn": "INT002",
            "patient_name": "Doe, John",
        })
        r = ris_client.get("/api/patients?q=INT002")
        assert r.status_code == 200
        pts = r.json()
        assert len(pts) == 1
        assert pts[0]["mrn"] == "INT002"
