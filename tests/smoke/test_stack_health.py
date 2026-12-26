"""
Smoke tests — require a running Docker Compose stack.
Run after `make up` or on merge to main via CI.

These tests check that all core services pass their health endpoints.
The body is checked too: nginx answers 200 with the portal page for any
path it does not route.
"""
import pytest
import httpx

BASE = "http://localhost"

CORE_HEALTH_ENDPOINTS = [
    ("/mpi/api/health", "mpi"),
    ("/integration-hub/api/health", "integration-hub"),
    ("/hl7/api/health", "hl7"),
    ("/admin/api/health", "admin"),
]


@pytest.mark.smoke
@pytest.mark.parametrize("path,service", CORE_HEALTH_ENDPOINTS)
def test_service_is_healthy(path: str, service: str) -> None:
    resp = httpx.get(f"{BASE}{path}", timeout=10)
    assert resp.status_code == 200, f"{service} health check failed: {resp.status_code}"
    body = resp.json()
    assert body["service"] == service
    # The hub reports "degraded" when no clinical profile is running.
    assert body["status"] in ("ok", "degraded")


@pytest.mark.smoke
def test_keycloak_has_the_realm() -> None:
    """Nobody can sign in without it, and no service above needs it to be healthy."""
    resp = httpx.get(f"{BASE}/keycloak/realms/openhis", timeout=10)
    assert resp.status_code == 200, f"Keycloak realm not found: {resp.status_code}"
    assert resp.json()["realm"] == "openhis"
