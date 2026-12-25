def test_create_order(client, patient):
    r = client.post("/api/orders", json={
        "patient_id": patient["id"], "modality": "MR", "body_part": "BRAIN"
    })
    assert r.status_code == 201
    assert r.json()["modality"] == "MR"
    assert r.json()["accession_number"] is not None

def test_list_orders(client, order):
    r = client.get("/api/orders")
    assert r.status_code == 200
    assert len(r.json()) >= 1

def test_list_orders_by_status(client, order):
    r = client.get("/api/orders?status=PENDING")
    assert all(o["status"] == "PENDING" for o in r.json())

def test_update_order_status(client, order):
    r = client.patch(f"/api/orders/{order['id']}", json={"status": "INPROGRESS"})
    assert r.status_code == 200
    assert r.json()["status"] == "INPROGRESS"

def test_cancel_order(client, order):
    r = client.delete(f"/api/orders/{order['id']}")
    assert r.status_code == 204

def test_cancel_nonexistent_order(client):
    assert client.delete("/api/orders/99999").status_code == 404


def _add_order(client, mrn):
    pid = client.post("/api/patients", json={"patient_name": mrn, "mrn": mrn}).json()["id"]
    return client.post("/api/orders", json={"patient_id": pid, "modality": "CT"}).json()["id"]


def test_list_orders_of_one_patient(client):
    """DEF-043: an exact match, combined with the other filters."""
    ids = {mrn: _add_order(client, mrn) for mrn in ("MRN-1", "MRN-12", "mrn-1")}

    def listed(**params):
        r = client.get("/api/orders", params=params)
        assert r.status_code == 200, r.text
        return [o["id"] for o in r.json()]

    assert listed(mrn="MRN-1") == [ids["MRN-1"]]
    assert listed(mrn="MRN-1", status="COMPLETED") == []
    assert listed(mrn="MRN-") == []
    # An empty MRN designates no patient: it is not a request for everything.
    assert listed(mrn="") == []
    assert len(listed()) == 3


def test_order_counts_hold_numbers_only(client, patient):
    assert client.get("/api/orders/counts").json() == {"by_status": {}}
    for status in ("PENDING", "PENDING", "COMPLETED", "CANCELLED"):
        client.post("/api/orders", json={
            "patient_id": patient["id"], "modality": "CT", "status": status})
    assert client.get("/api/orders/counts").json() == {
        "by_status": {"PENDING": 2, "COMPLETED": 1, "CANCELLED": 1}}
