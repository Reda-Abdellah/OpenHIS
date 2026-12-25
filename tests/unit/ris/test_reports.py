import json
import time
from concurrent.futures import ThreadPoolExecutor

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


# ── DEF-027: a final report is immutable; corrections are addenda ────────────

@pytest.fixture
def final_report(client, order, hub):
    return client.post("/api/reports", json={
        "order_id": order["id"], "status": "FINAL",
        "findings": "8 mm nodule.", "impression": "Nodule, right lobe."}).json()


@pytest.mark.parametrize("body", [
    {"impression": "Normal."},
    {"findings": "Clear."},
    {"status": "DRAFT"},
    {"status": "FINAL"},
    {"status": "ADDENDUM", "impression": "Normal."},   # what the old front-end sent
])
def test_final_report_cannot_be_rewritten(client, final_report, body):
    r = client.put(f"/api/reports/{final_report['id']}", json=body)
    assert r.status_code == 409, r.text
    assert client.get(f"/api/reports/order/{final_report['order_id']}").json() == final_report


def test_save_racing_with_a_finalisation_is_refused(client, order):
    """The status check and the write are one transaction: a draft save that
    starts while another session finalises must not land on the final text."""
    from database import get_db
    draft = client.post("/api/reports", json={"order_id": order["id"], "impression": "Nodule."}).json()
    with ThreadPoolExecutor(1) as pool:
        with get_db() as db:
            db.execute("UPDATE reports SET status='FINAL' WHERE id=?", (draft["id"],))
            save = pool.submit(client.put, f"/api/reports/{draft['id']}", json={"impression": "Normal."})
            time.sleep(0.3)
        assert save.result().status_code == 409
    assert client.get(f"/api/reports/order/{order['id']}").json()["impression"] == "Nodule."


def test_addendum_keeps_the_original_and_records_author_and_time(client, final_report):
    url = f"/api/reports/{final_report['id']}"
    r = client.post(f"{url}/addendum", json={"text": "Left lobe, not right."})
    assert r.status_code == 201, r.text
    client.post(f"{url}/addendum", json={"text": "Discussed by phone."})

    report = client.get(f"/api/reports/order/{final_report['order_id']}").json()
    assert report["status"] == "ADDENDUM"
    assert report["finalized_at"] == final_report["finalized_at"]
    assert report["findings"] == final_report["findings"]
    first, second = report["addenda"]
    assert (first["text"], second["text"]) == ("Left lobe, not right.", "Discussed by phone.")
    assert first["author"] == "dev" and first["created_at"]
    # Readers of `impression` get the original text first, then the corrections.
    assert report["impression"].startswith(final_report["impression"] + "\n\n--- ADDENDUM ")
    assert report["impression"].index(first["text"]) < report["impression"].index(second["text"])

    # The stored original is untouched, and the report stays locked.
    from database import get_db
    with get_db() as db:
        row = db.execute("SELECT impression FROM reports WHERE id=?", (final_report["id"],)).fetchone()
    assert row["impression"] == final_report["impression"]
    assert client.put(url, json={"status": "DRAFT"}).status_code == 409


def test_addendum_needs_a_final_report_and_a_text(client, order, final_report, patient):
    draft_order = client.post("/api/orders", json={"patient_id": patient["id"], "modality": "MR"}).json()
    draft = client.post("/api/reports", json={"order_id": draft_order["id"]}).json()
    assert client.post(f"/api/reports/{draft['id']}/addendum", json={"text": "x"}).status_code == 409
    assert client.post(f"/api/reports/{final_report['id']}/addendum", json={"text": "  "}).status_code == 422
    assert client.post("/api/reports/9999/addendum", json={"text": "x"}).status_code == 404


def test_addendum_status_cannot_be_set_directly(client, order, hub):
    body = {"order_id": order["id"], "status": "ADDENDUM"}
    assert client.post("/api/reports", json=body).status_code == 422
    draft = client.post("/api/reports", json={"order_id": order["id"]}).json()
    assert client.put(f"/api/reports/{draft['id']}", json={"status": "ADDENDUM"}).status_code == 422


def test_existing_database_gains_the_new_tables(client, final_report):
    """A database created before this version is upgraded by init_db(), data kept."""
    from database import get_db, init_db
    with get_db() as db:
        db.execute("DROP TABLE report_addenda")
    init_db()
    r = client.post(f"/api/reports/{final_report['id']}/addendum", json={"text": "Late note."})
    assert r.status_code == 201
    assert r.json()["impression"].startswith(final_report["impression"])
