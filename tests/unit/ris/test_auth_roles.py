"""
T-05 — RIS role-gate enforcement with REAL JWT validation (no DEV_MODE).

Boots the RIS app via tests/auth/harness.py (DEV_MODE=false, in-memory JWKS)
and asserts per-route 401 (no token) / 403 (wrong role) / success (granted
role) for the orders and patients routers:

  GET    /api/orders             clinician | radiologist | admin
                                 | internal-sync (with ?mrn= only)
  GET    /api/orders/counts      clinician | radiologist | admin | platform-counts
  GET    /api/orders/{id}        clinician | radiologist | admin
  PUT    /api/orders/{id}        radiologist | admin
  DELETE /api/orders/{id}        admin
  GET    /api/patients[, /{id}]  clinician | radiologist | lab-tech | admin
  POST   /api/patients           clinician | admin
  PATCH  /api/patients/{id}      clinician | admin
  POST   /api/patients/from-ehr  clinician | admin
  DELETE /api/patients/{id}      admin

The catalog-driven sweep in tests/auth covers one probe path per service;
this module covers every newly gated RIS route. The autouse ``fresh_db``
fixture from this package's conftest still runs (DEV_MODE=true world), but
the module-scoped harness app is imported first with DEV_MODE=false baked
into its module constants, so enforcement here is unaffected.
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_AUTH_DIR = Path(__file__).resolve().parents[2] / "auth"
if str(_AUTH_DIR) not in sys.path:
    sys.path.insert(0, str(_AUTH_DIR))

import harness  # noqa: E402


@pytest.fixture(scope="module")
def ris(tmp_path_factory):
    """RIS app booted once for the module with real auth enforced."""
    tmp = str(tmp_path_factory.mktemp("ris_auth_roles"))
    env = {
        "DB_PATH": f"{tmp}/ris.db",
        "ROOT_PATH": "",
        "FHIR_BRIDGE_URL": "",
        "OPENMRS_URL": "http://localhost:19999",
        "OPENMRS_USER": "admin",
        "OPENMRS_PASS": "admin",
        "POLL_INTERVAL_S": "99999",
    }
    with harness.isolated_service("ris", env=env, init_db=True) as app:
        yield TestClient(app, raise_server_exceptions=False)


def _mk_patient(client: TestClient, mrn: str) -> dict:
    r = client.post(
        "/api/patients",
        json={"mrn": mrn, "patient_name": f"Auth Roles {mrn}"},
        headers=harness.auth_header(["admin"]),
    )
    assert r.status_code == 201, r.text
    return r.json()


# ── orders ───────────────────────────────────────────────────────────────────

ORDER_BODY = {"status": "IN_PROGRESS"}


@pytest.mark.parametrize(
    "method,path,json_body",
    [
        ("get", "/api/orders/1", None),
        ("put", "/api/orders/1", ORDER_BODY),
        ("delete", "/api/orders/1", None),
    ],
)
def test_order_item_routes_reject_missing_token(ris, method, path, json_body):
    resp = ris.request(method, path, json=json_body)
    assert resp.status_code == 401, resp.text


@pytest.mark.parametrize(
    "method,path,json_body,denied_roles",
    [
        # GET item: nurse has no read access at all.
        ("get", "/api/orders/1", None, ["nurse"]),
        # PUT item: clinicians may read orders but not modify them.
        ("put", "/api/orders/1", ORDER_BODY, ["clinician", "nurse"]),
        # DELETE (cancel): admin-only — even radiologists are denied.
        ("delete", "/api/orders/1", None, ["radiologist", "clinician"]),
    ],
)
def test_order_item_routes_reject_wrong_role(ris, method, path, json_body, denied_roles):
    resp = ris.request(
        method, path, json=json_body, headers=harness.auth_header(denied_roles)
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.parametrize(
    "method,path,json_body,granted_role",
    [
        ("get", "/api/orders/999", None, "clinician"),
        ("get", "/api/orders/999", None, "radiologist"),
        ("put", "/api/orders/999", ORDER_BODY, "radiologist"),
        ("delete", "/api/orders/999", None, "admin"),
    ],
)
def test_order_item_routes_clear_auth_with_granted_role(ris, method, path, json_body, granted_role):
    # No order with id 999 exists — 404 proves the auth layers let us through
    # to the handler.
    resp = ris.request(
        method, path, json=json_body, headers=harness.auth_header([granted_role])
    )
    assert resp.status_code == 404, resp.text


def test_order_full_lifecycle_with_granted_roles(ris):
    patient = _mk_patient(ris, "AUTH-ORD-1")
    created = ris.post(
        "/api/orders",
        json={"patient_id": patient["id"], "modality": "CT"},
        headers=harness.auth_header(["radiologist"]),
    )
    assert created.status_code == 201, created.text
    oid = created.json()["id"]

    assert ris.get(
        f"/api/orders/{oid}", headers=harness.auth_header(["clinician"])
    ).status_code == 200
    assert ris.put(
        f"/api/orders/{oid}", json=ORDER_BODY,
        headers=harness.auth_header(["radiologist"]),
    ).status_code == 200
    assert ris.delete(
        f"/api/orders/{oid}", headers=harness.auth_header(["admin"])
    ).status_code == 204


# ── patients ─────────────────────────────────────────────────────────────────

CREATE_BODY = {"mrn": "AUTH-PT-X", "patient_name": "Auth Denied"}
FROM_EHR_BODY = {"mrn": "AUTH-EHR-X", "patient_name": "Auth Denied"}


@pytest.mark.parametrize(
    "method,path,json_body",
    [
        ("get", "/api/patients", None),
        ("get", "/api/patients/1", None),
        ("post", "/api/patients", CREATE_BODY),
        ("patch", "/api/patients/1", {"sex": "F"}),
        ("delete", "/api/patients/1", None),
        ("post", "/api/patients/from-ehr", FROM_EHR_BODY),
    ],
)
def test_patient_routes_reject_missing_token(ris, method, path, json_body):
    resp = ris.request(method, path, json=json_body)
    assert resp.status_code == 401, resp.text


@pytest.mark.parametrize(
    "method,path,json_body,denied_roles",
    [
        # Reads: any clinical role passes, plain nurse does not.
        ("get", "/api/patients", None, ["nurse"]),
        ("get", "/api/patients/1", None, ["nurse"]),
        # Writes: read-only roles (radiologist, lab-tech) are denied.
        ("post", "/api/patients", CREATE_BODY, ["radiologist", "lab-tech"]),
        ("patch", "/api/patients/1", {"sex": "F"}, ["radiologist", "lab-tech"]),
        ("post", "/api/patients/from-ehr", FROM_EHR_BODY, ["radiologist", "lab-tech"]),
        # Delete: admin-only — even clinicians are denied.
        ("delete", "/api/patients/1", None, ["clinician", "radiologist", "lab-tech"]),
    ],
)
def test_patient_routes_reject_wrong_role(ris, method, path, json_body, denied_roles):
    resp = ris.request(
        method, path, json=json_body, headers=harness.auth_header(denied_roles)
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.parametrize("role", ["clinician", "radiologist", "lab-tech", "admin"])
def test_patient_list_allows_every_read_role(ris, role):
    resp = ris.get("/api/patients", headers=harness.auth_header([role]))
    assert resp.status_code == 200, resp.text


def test_patient_write_routes_accept_clinician(ris):
    created = ris.post(
        "/api/patients",
        json={"mrn": "AUTH-PT-1", "patient_name": "Auth Roles Create"},
        headers=harness.auth_header(["clinician"]),
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    assert ris.get(
        f"/api/patients/{pid}", headers=harness.auth_header(["lab-tech"])
    ).status_code == 200
    assert ris.patch(
        f"/api/patients/{pid}", json={"sex": "F"},
        headers=harness.auth_header(["clinician"]),
    ).status_code == 200

    upsert = ris.post(
        "/api/patients/from-ehr",
        json={"mrn": "AUTH-EHR-1", "patient_name": "Auth Roles EHR"},
        headers=harness.auth_header(["clinician"]),
    )
    assert upsert.status_code == 200, upsert.text

    assert ris.delete(
        f"/api/patients/{pid}", headers=harness.auth_header(["admin"])
    ).status_code == 204


# ── reports: the author is the authenticated user (DEF-028) ──────────────────

ANN = {"username": "alee", "name": "Ann Lee"}
BOB = {"username": "bmartin", "name": "Bob Martin"}


def _mk_order(client: TestClient, mrn: str) -> int:
    r = client.post(
        "/api/orders",
        json={"patient_id": _mk_patient(client, mrn)["id"], "modality": "CT"},
        headers=harness.auth_header(["radiologist"]),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("status", ["DRAFT", "FINAL"])
def test_report_author_comes_from_the_token(ris, status):
    r = ris.post(
        "/api/reports",
        json={"order_id": _mk_order(ris, f"AUTH-REP-{status}"), "status": status,
              "radiologist": "Dr Someone Else"},
        headers=harness.auth_header(["radiologist"], **ANN),
    )
    assert r.status_code == 201, r.text
    assert r.json()["radiologist"] == "Ann Lee (alee)"


def test_report_is_signed_by_whoever_finalises_it(ris):
    ann = harness.auth_header(["radiologist"], **ANN)
    bob = harness.auth_header(["radiologist"], **BOB)
    rid = ris.post("/api/reports", json={"order_id": _mk_order(ris, "AUTH-REP-SIGN")},
                   headers=ann).json()["id"]

    # Saving a draft neither changes the author nor lets the body choose one.
    saved = ris.put(f"/api/reports/{rid}", headers=bob,
                    json={"findings": "Clear.", "radiologist": "Dr Someone Else"})
    assert saved.json()["radiologist"] == "Ann Lee (alee)"

    final = ris.put(f"/api/reports/{rid}", headers=bob,
                    json={"status": "FINAL", "radiologist": "Dr Someone Else"})
    assert final.status_code == 200, final.text
    assert final.json()["radiologist"] == "Bob Martin (bmartin)"

    addendum = ris.post(f"/api/reports/{rid}/addendum", json={"text": "Note."}, headers=ann)
    assert addendum.json()["addenda"][0]["author"] == "Ann Lee (alee)"
    assert addendum.json()["radiologist"] == "Bob Martin (bmartin)"


def test_report_author_falls_back_to_the_login(ris):
    """`name` is absent from the token when the account has no first/last name."""
    r = ris.post("/api/reports", json={"order_id": _mk_order(ris, "AUTH-REP-LOGIN")},
                 headers=harness.auth_header(["radiologist"], username="alee"))
    assert r.json()["radiologist"] == "alee"


# ── reports: read back by the integration-hub's service account ──────────────

def test_hub_service_account_can_read_a_report(ris):
    oid = _mk_order(ris, "AUTH-REP-HUB")
    rid = ris.post(
        "/api/reports", json={"order_id": oid, "status": "FINAL", "impression": "Normal."},
        headers=harness.auth_header(["radiologist"], **ANN),
    ).json()["id"]
    machine = harness.auth_header(["internal-sync"])

    by_id = ris.get(f"/api/reports/{rid}", headers=machine)
    assert by_id.status_code == 200, by_id.text
    report = by_id.json()
    assert report["mrn"] == "AUTH-REP-HUB"
    assert (report["id"], report["order_id"], report["status"]) == (rid, oid, "FINAL")
    assert {"impression", "findings", "technique", "recommendation", "radiologist",
            "modality", "body_part", "accession_number", "finalized_at",
            "patient_name", "birth_date", "sex"} <= report.keys()
    # The route the hub calls today returns the same document.
    by_order = ris.get(f"/api/reports/order/{oid}", headers=machine)
    assert by_order.status_code == 200, by_order.text
    assert by_order.json() == report


@pytest.mark.parametrize("path", ["/api/reports/999", "/api/reports/order/999"])
def test_report_item_read_gates(ris, path):
    assert ris.get(path).status_code == 401
    assert ris.get(path, headers=harness.auth_header(["patient", "nurse"])).status_code == 403
    assert ris.get(path, headers=harness.auth_header(["clinician"])).status_code == 404


def test_hub_service_account_cannot_write_or_list_reports(ris):
    machine = harness.auth_header(["internal-sync"])
    assert ris.get("/api/reports", headers=machine).status_code == 403
    assert ris.post("/api/reports", json={"order_id": 1}, headers=machine).status_code == 403
    assert ris.put("/api/reports/1", json={"findings": "x"}, headers=machine).status_code == 403
    assert ris.post("/api/reports/1/addendum", json={"text": "x"}, headers=machine).status_code == 403


# ── orders: one patient's, for the integration-hub (DEF-043) ─────────────────

def test_hub_service_account_lists_one_patient_only(ris):
    oid = _mk_order(ris, "AUTH-HUB-A")
    _mk_order(ris, "AUTH-HUB-B")
    machine = harness.auth_header(["internal-sync"])

    r = ris.get("/api/orders", params={"mrn": "AUTH-HUB-A"}, headers=machine)
    assert r.status_code == 200, r.text
    assert [(o["id"], o["mrn"]) for o in r.json()] == [(oid, "AUTH-HUB-A")]

    for path in ("/api/orders", "/api/orders?status=COMPLETED", "/api/worklist",
                 "/api/worklist?mrn=AUTH-HUB-A", f"/api/orders/{oid}"):
        assert ris.get(path, headers=machine).status_code == 403, path


def test_order_list_gates(ris):
    path = "/api/orders?mrn=AUTH-HUB-A"
    assert ris.get(path).status_code == 401
    assert ris.get(path, headers=harness.auth_header(["patient", "nurse"])).status_code == 403
    for role in ("clinician", "radiologist", "admin"):
        assert ris.get("/api/orders", headers=harness.auth_header([role])).status_code == 200


# ── orders: counted by the analytics service account (DEF-049) ───────────────

def test_machine_role_counts_orders_and_reads_none(ris):
    before = ris.get("/api/orders/counts", headers=harness.auth_header(["admin"])).json()["by_status"]
    oid = _mk_order(ris, "AUTH-ANALYTICS")
    machine = harness.auth_header(["platform-counts"])

    r = ris.get("/api/orders/counts", headers=machine)
    assert r.status_code == 200, r.text
    assert r.json() == {"by_status": {**before, "PENDING": before.get("PENDING", 0) + 1}}

    for method, path, body in [
        ("get", "/api/orders", None),
        ("get", "/api/orders?mrn=AUTH-ANALYTICS", None),
        ("get", "/api/worklist", None),
        ("get", f"/api/orders/{oid}", None),
        ("post", "/api/orders", {"patient_id": 1, "modality": "CT"}),
        ("put", f"/api/orders/{oid}", ORDER_BODY),
        ("patch", f"/api/orders/{oid}", ORDER_BODY),
        ("delete", f"/api/orders/{oid}", None),
    ]:
        assert ris.request(method, path, json=body, headers=machine).status_code == 403, (method, path)


def test_order_counts_gate(ris):
    path = "/api/orders/counts"
    assert ris.get(path).status_code == 401
    assert ris.get(path, headers=harness.auth_header(["patient", "nurse"])).status_code == 403
    for role in ("clinician", "radiologist", "admin"):
        assert ris.get(path, headers=harness.auth_header([role])).status_code == 200, role
