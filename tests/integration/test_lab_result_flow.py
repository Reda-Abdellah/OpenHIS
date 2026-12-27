"""
Integration: lab order + result cross-service flow (new architecture).

Flow:
  1. OpenMRS has a ServiceRequest (lab order)
     → Hub polls OpenMRS → stores it in the FHIR store of OpenELIS
  2. OpenELIS finalises a DiagnosticReport
     → Hub polls OpenELIS → posts it back to OpenMRS
"""
import os
import respx
import httpx

OMRS = "http://openmrs-int-test:9997"
OMRS_FHIR = f"{OMRS}/openmrs/ws/fhir2/R4"


def _mock_keycloak_token(mock):
    # Adapter data-path calls (_auth_headers() in openmrs.py) fetch a service
    # token before any FHIR read/write, so respx blocks exercising those must
    # mock the token endpoint (root conftest sets KEYCLOAK_TOKEN_URL to a
    # non-resolvable test address). NOTE: this applies to DATA calls only —
    # health_check() probes are unauthenticated since the DEF-001 fix.
    token_url = os.environ["KEYCLOAK_TOKEN_URL"]
    mock.post(token_url).mock(
        return_value=httpx.Response(200, json={"access_token": "test-tok", "expires_in": 3600})
    )

FHIR_SR = {
    "resourceType": "ServiceRequest",
    "id": "sr-001",
    "status": "active",
    "intent": "order",
    "code": {"coding": [{"code": "CBC", "display": "Complete Blood Count"}]},
    "subject": {"reference": "Patient/omrs-uuid-001"},
    "identifier": [{"value": "SR-001"}],
}

FHIR_SR_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [{"resource": FHIR_SR}],
}

FHIR_DR = {
    "resourceType": "DiagnosticReport",
    "id": "dr-001",
    "status": "final",
    "code": {"text": "CBC"},
    "issued": "2026-03-25T10:00:00Z",
    "subject": {"reference": "Patient/oe-uuid-001"},
    "result": [{"reference": "Observation/obs-001"}],
}

FHIR_RESULT_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [{"resource": {"resourceType": "Observation", "id": "obs-001", "status": "final"}},
              {"resource": FHIR_DR}],
}


# ── Hub order routing ─────────────────────────────────────────────────────────

class TestHubLabOrderRouting:
    """Integration Hub routes OpenMRS ServiceRequests to OpenELIS."""

    def test_hub_event_report_final_returns_queued(self, hub_client):
        """The /api/events/report-final endpoint accepts and queues payloads."""
        r = hub_client.post("/api/events/report-final", json={
            "report_id": 10, "order_id": 5,
            "impression": "Haemoglobin 13.2 g/dL — within normal range.",
            "status": "FINAL",
        })
        assert r.status_code == 200
        assert r.json()["status"] == "queued"

    def test_hub_openelis_service_search_idempotent(self, hub_client):
        """
        The openelis service layer searches before creating to avoid duplicates.
        """
        import asyncio, sys
        existing_patient = {
            "resourceType": "Patient", "id": "oe-existing",
            "identifier": [{"system": "http://openelis-global.org/pat_stNumber",
                            "value": "omrs-uuid-001"}],
        }

        with respx.mock:
            from app.services import openelis
            respx.get(f"{openelis._STORE}/Patient").mock(
                return_value=httpx.Response(200, json={
                    "entry": [{"resource": existing_patient}]
                })
            )
            result = asyncio.get_event_loop().run_until_complete(
                openelis.upsert_patient({
                    "id": "omrs-uuid-001",
                    "identifier": [{"value": "INT001"}],
                    "name": [{"family": "Test", "given": ["Patient"]}],
                })
            )

        # Should return the existing patient id (no create was needed)
        assert result == "oe-existing"

    def test_hub_openmrs_service_posts_diagnostic_report(self, hub_client):
        """OpenMRS service layer correctly POSTs DiagnosticReport."""
        import asyncio

        with respx.mock:
            _mock_keycloak_token(respx)
            respx.post(f"{OMRS_FHIR}/DiagnosticReport").mock(
                return_value=httpx.Response(201, json={**FHIR_DR, "id": "created-dr"})
            )
            from app.services import openmrs
            created = asyncio.get_event_loop().run_until_complete(
                openmrs.post_resource(FHIR_DR)
            )

        assert created == "created-dr"


# ── Hub result routing ────────────────────────────────────────────────────────

class TestHubLabResultRouting:
    """Integration Hub routes completed OpenELIS results back to OpenMRS."""

    def test_hub_openelis_get_results(self, hub_client):
        """OpenELIS service layer fetches validated results with their report.

        Reads target the backing FHIR store, not OE's own servlet — the
        LIS writes DiagnosticReports only to the store (D-01/DEF-012).
        """
        import asyncio

        with respx.mock:
            _mock_keycloak_token(respx)
            from app.services import openelis
            respx.get(f"{openelis._STORE}/Observation", params={
                "status": "final", "_lastUpdated": "ge2026-03-25T10:00:00Z"}).mock(
                return_value=httpx.Response(200, json=FHIR_RESULT_BUNDLE)
            )
            results = asyncio.get_event_loop().run_until_complete(
                openelis.get_results(1774432800)
            )

        assert [(o["id"], report["id"]) for o, report in results] == [("obs-001", "dr-001")]

    def test_hub_omrs_get_service_requests(self, hub_client):
        """OpenMRS service layer fetches the orders recorded since a date."""
        import asyncio

        with respx.mock:
            _mock_keycloak_token(respx)
            respx.get(f"{OMRS_FHIR}/ServiceRequest", params={
                "_lastUpdated": "ge2026-03-25T10:00:00Z", "_count": "100"}).mock(
                return_value=httpx.Response(200, json=FHIR_SR_BUNDLE)
            )
            from app.services import openmrs
            orders = asyncio.get_event_loop().run_until_complete(
                openmrs.get_service_requests(1774432800)
            )

        assert len(orders) == 1
        assert orders[0]["id"] == "sr-001"
