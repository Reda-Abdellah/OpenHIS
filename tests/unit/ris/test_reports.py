import json

import httpx
import pytest
import respx

HUB = "http://hub-test"


@pytest.fixture
def hub(monkeypatch):
    """The integration-hub (and Keycloak's token endpoint) at the HTTP boundary."""
    monkeypatch.setenv("FHIR_BRIDGE_URL", HUB)
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://localhost:19999/token").mock(
            return_value=httpx.Response(200, json={"access_token": "ris-sa-token", "expires_in": 300}))
        yield mock.post(f"{HUB}/api/events/report-final").mock(
            return_value=httpx.Response(200, json={"status": "queued"}))


def _sent(route) -> list[dict]:
    return [json.loads(call.request.content) for call in route.calls]


def test_create_report(client, order):
    r = client.post("/api/reports", json={
        "order_id": order["id"], "radiologist": "Dr. House",
        "technique": "Standard CT", "findings": "No acute findings.",
        "impression": "Normal study.", "status": "DRAFT"
    })
    assert r.status_code == 201
    assert r.json()["status"] == "DRAFT"

def test_duplicate_report_rejected(client, order):
    payload = {"order_id": order["id"], "status": "DRAFT"}
    client.post("/api/reports", json=payload)
    r = client.post("/api/reports", json=payload)
    assert r.status_code == 409

def test_get_report_by_order(client, order):
    client.post("/api/reports", json={"order_id": order["id"]})
    r = client.get(f"/api/reports/order/{order['id']}")
    assert r.status_code == 200
    assert r.json()["order_id"] == order["id"]

def test_update_report_to_final(client, order):
    rep = client.post("/api/reports", json={"order_id": order["id"], "status": "DRAFT"}).json()
    r = client.put(f"/api/reports/{rep['id']}", json={"status": "FINAL", "impression": "Normal."})
    assert r.status_code == 200
    assert r.json()["status"] == "FINAL"

def test_invalid_report_status(client, order):
    r = client.post("/api/reports", json={"order_id": order["id"], "status": "BOGUS"})
    assert r.status_code == 422

def test_list_reports(client, order):
    client.post("/api/reports", json={"order_id": order["id"]})
    r = client.get("/api/reports")
    assert r.status_code == 200
    assert len(r.json()) >= 1


# ── DEF-026: a report becomes FINAL the same way whichever route is used ─────

def _finalize_with_post(client, order_id):
    return client.post("/api/reports", json={
        "order_id": order_id, "status": "FINAL", "impression": "Normal."})


def _finalize_with_put(client, order_id):
    rep = client.post("/api/reports", json={"order_id": order_id}).json()
    return client.put(f"/api/reports/{rep['id']}", json={"status": "FINAL", "impression": "Normal."})


@pytest.mark.parametrize("finalize", [_finalize_with_post, _finalize_with_put])
def test_finalisation_has_the_same_effects_on_every_route(client, order, hub, finalize):
    r = finalize(client, order["id"])
    assert r.status_code in (200, 201)
    report = r.json()
    assert report["status"] == "FINAL"
    assert report["finalized_at"]
    assert report["order_status"] == "COMPLETED"
    assert client.get(f"/api/orders/{order['id']}").json()["status"] == "COMPLETED"
    assert _sent(hub) == [{"report_id": report["id"], "order_id": order["id"]}]


def test_draft_creation_does_not_finalise(client, order, hub):
    report = client.post("/api/reports", json={"order_id": order["id"]}).json()
    assert report["finalized_at"] is None
    assert report["order_status"] == "PENDING"
    assert not hub.called
