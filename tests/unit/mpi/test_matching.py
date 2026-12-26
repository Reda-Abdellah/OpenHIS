"""
HTTP-level tests for services/mpi/routers/matching.py — the duplicate-detection
review queue.

Workflow under test:

    POST /api/matching/run                  → scan active patients, write
                                              match_candidates rows above the
                                              0.70 threshold (idempotent on
                                              (master_id_a, master_id_b))

    GET  /api/matching/candidates           → list pending (or any status)

    POST /api/matching/candidates/{id}/resolve
                                            → confirmed_no_match: close the pair
                                            → confirmed_match: merge it into
                                              surviving_id (DEF-022)

    POST /api/matching/requests             → another system says that two
                                              patients are one: queue the pair,
                                              merge nothing (DEF-021)
"""
import os
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_AUTH_DIR = str(Path(__file__).resolve().parents[2] / "auth")
if _AUTH_DIR not in sys.path:
    sys.path.insert(0, _AUTH_DIR)

import harness  # noqa: E402


def _new(client, **overrides):
    body = {
        "mrn": f"M-{uuid.uuid4().hex[:6]}",
        "firstname": "Test", "lastname": "Patient",
        "birthdate": "1980-01-01", "sex": "M",
    }
    body.update(overrides)
    r = client.post("/api/patients", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ── POST /api/matching/run ────────────────────────────────────────────────────


def test_run_creates_candidate_for_demographic_duplicate(client):
    """Two patients with identical demographics (different MRN) → one candidate."""
    p1 = _new(client, firstname="John", lastname="Doe",
              birthdate="1980-01-01", sex="M", mrn="DUP-A")
    p2 = _new(client, firstname="John", lastname="Doe",
              birthdate="1980-01-01", sex="M", mrn="DUP-B")

    r = client.post("/api/matching/run")
    assert r.status_code == 200
    body = r.json()
    assert body["patients_scanned"] == 2
    assert body["candidates_created"] == 1

    rows = client.get("/api/matching/candidates").json()
    assert len(rows) == 1
    pair = {rows[0]["master_id_a"], rows[0]["master_id_b"]}
    assert pair == {p1["id"], p2["id"]}
    assert rows[0]["score"] >= 0.70


def test_run_no_candidates_for_distinct_patients(client):
    _new(client, firstname="Alice", lastname="Aaa",
         birthdate="1980-01-01", sex="F", mrn="NM-A")
    _new(client, firstname="Bob",   lastname="Zzz",
         birthdate="1995-12-31", sex="M", mrn="NM-B")
    r = client.post("/api/matching/run")
    assert r.json()["candidates_created"] == 0
    assert client.get("/api/matching/candidates").json() == []


def test_run_is_idempotent(client):
    """Re-running should not duplicate existing candidates (UNIQUE constraint)."""
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="IDEM-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="IDEM-B")

    first  = client.post("/api/matching/run").json()
    second = client.post("/api/matching/run").json()

    assert first["candidates_created"] == 1
    assert second["candidates_created"] == 0
    assert len(client.get("/api/matching/candidates").json()) == 1


def test_run_skips_merged_patients(client, db):
    """Merged records must not appear in the matching pool."""
    p1 = _new(client, firstname="Same", lastname="Person",
              birthdate="1980-01-01", sex="M", mrn="SKIP-A")
    p2 = _new(client, firstname="Same", lastname="Person",
              birthdate="1980-01-01", sex="M", mrn="SKIP-B")
    with db() as conn:
        conn.execute(
            "UPDATE master_patients SET status='merged', merged_into=? WHERE id=?",
            (p1["id"], p2["id"]),
        )
    r = client.post("/api/matching/run")
    assert r.json()["patients_scanned"] == 1
    assert r.json()["candidates_created"] == 0


def test_run_compares_names_in_arabic_script(client):
    """DEF-024: identical Arabic names were never flagged."""
    _new(client, firstname="أحمد", lastname="الفاسي", mrn="AR-A")
    _new(client, firstname="احمد", lastname="الفاسى", mrn="AR-B")
    _new(client, firstname="يوسف", lastname="بوزيد", mrn="AR-C")  # same birthdate and sex
    client.post("/api/matching/run")
    (cand,) = client.get("/api/matching/candidates").json()
    assert {cand["mrn_a"], cand["mrn_b"]} == {"AR-A", "AR-B"}
    assert cand["score"] == pytest.approx(0.99)


# ── GET /api/matching/candidates ──────────────────────────────────────────────


def test_list_candidates_empty(client):
    assert client.get("/api/matching/candidates").json() == []


def test_list_candidates_includes_join_columns(client):
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="JOIN-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="JOIN-B")
    client.post("/api/matching/run")
    rows = client.get("/api/matching/candidates").json()
    assert rows
    row = rows[0]
    # Demographics joined in for the review UI
    assert "name_a" in row and "mrn_a" in row
    assert "name_b" in row and "mrn_b" in row
    assert "John" in row["name_a"]


def test_list_candidates_filter_by_status(client):
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="FS-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="FS-B")
    client.post("/api/matching/run")
    cid = client.get("/api/matching/candidates").json()[0]["id"]
    client.post(f"/api/matching/candidates/{cid}/resolve",
                json={"decision": "confirmed_no_match"})

    pending = client.get("/api/matching/candidates?status=pending").json()
    assert pending == []
    resolved = client.get("/api/matching/candidates?status=confirmed_no_match").json()
    assert len(resolved) == 1


# ── POST /api/matching/candidates/{cid}/resolve ───────────────────────────────


def test_resolve_confirmed_no_match_updates_status(client):
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="RNM-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="RNM-B")
    client.post("/api/matching/run")
    cid = client.get("/api/matching/candidates").json()[0]["id"]

    r = client.post(f"/api/matching/candidates/{cid}/resolve",
                    json={"decision": "confirmed_no_match",
                          "reviewed_by": "alice"})
    assert r.status_code == 200
    assert r.json()["decision"] == "confirmed_no_match"


def test_resolve_invalid_decision_returns_400(client):
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="BAD-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="BAD-B")
    client.post("/api/matching/run")
    cid = client.get("/api/matching/candidates").json()[0]["id"]

    r = client.post(f"/api/matching/candidates/{cid}/resolve",
                    json={"decision": "maybe"})
    assert r.status_code == 400


def test_resolve_unknown_candidate_returns_404(client):
    r = client.post("/api/matching/candidates/9999999/resolve",
                    json={"decision": "confirmed_no_match"})
    assert r.status_code == 404


def test_resolve_records_authenticated_reviewer(client, db):
    """DEF-022: the reviewer is the caller, not a name typed in the body."""
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="REV-A")
    _new(client, firstname="John", lastname="Doe",
         birthdate="1980-01-01", sex="M", mrn="REV-B")
    client.post("/api/matching/run")
    cid = client.get("/api/matching/candidates").json()[0]["id"]
    client.post(f"/api/matching/candidates/{cid}/resolve",
                json={"decision": "confirmed_no_match", "reviewed_by": "bob"})
    with db() as conn:
        row = conn.execute(
            "SELECT reviewed_by, reviewedat FROM match_candidates WHERE id=?",
            (cid,),
        ).fetchone()
    assert row["reviewed_by"] == "dev"  # DEV_MODE identity, not "bob"
    assert row["reviewedat"]


# ── DEF-022: confirming a duplicate merges it, under the caller's identity ────


def _pair(client, prefix):
    """Two identical patients and the pending candidate between them."""
    a = _new(client, firstname="John", lastname="Doe", mrn=f"{prefix}-A")
    b = _new(client, firstname="John", lastname="Doe", mrn=f"{prefix}-B")
    client.post("/api/matching/run")
    (cand,) = client.get("/api/matching/candidates").json()
    return a, b, cand["id"]


def _resolve(client, cid, decision="confirmed_match", headers=None, **body):
    return client.post(f"/api/matching/candidates/{cid}/resolve",
                       json={"decision": decision, **body}, headers=headers)


def _active(client):
    return {p["mrn"] for p in client.get("/api/patients").json()}


@pytest.mark.parametrize("keep", ["A", "B"])
def test_confirmed_match_merges_into_the_named_survivor(client, keep):
    a, b, cid = _pair(client, "CM")
    survivor, retired = (a, b) if keep == "A" else (b, a)
    client.post("/api/crossref", json={
        "master_id": retired["id"], "system": "openmrs", "system_id": "omrs-cm"})

    r = _resolve(client, cid, surviving_id=survivor["id"])

    assert r.status_code == 200, r.text
    assert _active(client) == {survivor["mrn"]}
    gone = client.get(f"/api/patients/{retired['id']}").json()
    assert (gone["status"], gone["merged_into"]) == ("merged", survivor["id"])
    kept = client.get(f"/api/patients/{survivor['id']}").json()
    assert [x["system_id"] for x in kept["cross_references"]] == ["omrs-cm"]
    (closed,) = client.get("/api/matching/candidates?status=confirmed_match").json()
    assert (closed["id"], closed["reviewed_by"]) == (cid, "dev")


def test_confirmed_match_announces_the_survivor_on_the_bus(client, monkeypatch):
    import bus
    a, _, cid = _pair(client, "CMB")
    events = {}
    monkeypatch.setattr(bus, "publish", lambda t, p, **_: events.update({t: p}))
    _resolve(client, cid, surviving_id=a["id"])
    assert events["patient.synced"]["master_id"] == a["id"]
    assert events["patient.merged"]["surviving_mrn"] == "CMB-A"
    assert events["patient.merged"]["deprecated_mrn"] == "CMB-B"


@pytest.mark.parametrize("surviving_id", [None, "", "someone-else"])
def test_confirmed_match_never_guesses_the_survivor(client, surviving_id):
    *_, cid = _pair(client, "NS")
    r = _resolve(client, cid, surviving_id=surviving_id)
    assert r.status_code == 400
    assert "surviving_id" in r.json()["detail"]
    assert _active(client) == {"NS-A", "NS-B"}
    assert len(client.get("/api/matching/candidates").json()) == 1  # still to review


def test_pair_confirmed_before_the_fix_can_still_be_merged(client, db):
    """Older versions set the status and left both records active."""
    a, _, cid = _pair(client, "OLD")
    with db() as conn:
        conn.execute("UPDATE match_candidates SET status='confirmed_match' WHERE id=?", (cid,))
    assert _resolve(client, cid, surviving_id=a["id"]).status_code == 200
    assert _active(client) == {"OLD-A"}


def test_merged_pair_cannot_be_declared_different(client):
    a, _, cid = _pair(client, "UNDO")
    _resolve(client, cid, surviving_id=a["id"])
    assert _resolve(client, cid, "confirmed_no_match").status_code == 409
    assert len(client.get("/api/matching/candidates?status=confirmed_match").json()) == 1


def test_merge_moves_open_candidates_to_the_survivor(client):
    """Three duplicates: the pairs left after a merge must stay resolvable."""
    ids = {m: _new(client, firstname="John", lastname="Doe", mrn=m)["id"]
           for m in ("TRI-A", "TRI-B", "TRI-C")}
    client.post("/api/matching/run")
    assert len(client.get("/api/matching/candidates").json()) == 3

    client.post(f"/api/patients/{ids['TRI-A']}/merge", json={"merge_id": ids["TRI-B"]})

    (left,) = client.get("/api/matching/candidates").json()
    assert {left["mrn_a"], left["mrn_b"]} == {"TRI-A", "TRI-C"}
    assert _resolve(client, left["id"], surviving_id=ids["TRI-A"]).status_code == 200
    assert _active(client) == {"TRI-A"}


def test_merge_keeps_an_earlier_not_same_decision(client):
    ids = {m: _new(client, firstname="John", lastname="Doe", mrn=m)["id"]
           for m in ("DEC-A", "DEC-B", "DEC-C")}
    client.post("/api/matching/run")
    (ac,) = [c for c in client.get("/api/matching/candidates").json()
             if {c["mrn_a"], c["mrn_b"]} == {"DEC-A", "DEC-C"}]
    _resolve(client, ac["id"], "confirmed_no_match")
    client.post(f"/api/patients/{ids['DEC-A']}/merge", json={"merge_id": ids["DEC-B"]})
    assert client.get("/api/matching/candidates").json() == []


def test_concurrent_opposite_merges_keep_one_survivor(client, db):
    """A into B and B into A at the same time: the second one must be refused."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from routers.patients import merge_records
    a, b, _ = _pair(client, "RACE")
    with ThreadPoolExecutor(1) as pool:
        with db() as conn:
            merge_records(conn, a["id"], b["id"], "first")
            second = pool.submit(client.post, f"/api/patients/{b['id']}/merge",
                                 json={"merge_id": a["id"]})
            with pytest.raises(TimeoutError):
                second.result(timeout=0.5)  # waits for the first merge to commit
        assert second.result(timeout=5).status_code == 404
    assert _active(client) == {"RACE-A"}


@pytest.fixture
def real_auth(fresh_db):
    """MPI on the test database with JWT validation enforced (no DEV_MODE)."""
    env = {"ROOT_PATH": "", "REDIS_URL": "",
           "MPI_DATABASE_URL": os.environ["MPI_DATABASE_URL"]}
    with harness.isolated_service("mpi", env=env) as app:
        client = TestClient(app)
        client.headers.update(harness.auth_header(["admin"], username="setup"))
        yield client


def test_reviewer_and_merge_author_come_from_the_token(real_auth):
    a, _, cid = _pair(real_auth, "TOK")
    r = _resolve(real_auth, cid, surviving_id=a["id"], reviewed_by="someone-else",
                 performed_by="someone-else",
                 headers=harness.auth_header(["admin"], username="steward"))
    assert r.status_code == 200, r.text
    assert r.json()["reviewed_by"] == "steward"
    (closed,) = real_auth.get("/api/matching/candidates?status=confirmed_match").json()
    assert closed["reviewed_by"] == "steward"
    (merged,) = real_auth.get("/api/audit?action=merged").json()
    assert merged["performed_by"] == "steward"


def test_merge_route_author_comes_from_the_token(real_auth):
    a, b, _ = _pair(real_auth, "TOKM")
    real_auth.post(f"/api/patients/{a['id']}/merge",
                   json={"merge_id": b["id"], "performed_by": "someone-else"},
                   headers=harness.auth_header(["admin"], username="steward"))
    (merged,) = real_auth.get("/api/audit?action=merged").json()
    assert merged["performed_by"] == "steward"


def test_clinician_can_dismiss_but_not_merge(real_auth):
    """Merging identities stays admin-only, whichever route is used."""
    clinician = harness.auth_header(["clinician"], username="ward-doctor")
    a, _, cid = _pair(real_auth, "CLI")
    r = _resolve(real_auth, cid, surviving_id=a["id"], headers=clinician)
    assert r.status_code == 403
    assert _active(real_auth) == {"CLI-A", "CLI-B"}
    assert len(real_auth.get("/api/matching/candidates").json()) == 1

    r = _resolve(real_auth, cid, "confirmed_no_match", headers=clinician)
    assert (r.status_code, r.json()["reviewed_by"]) == (200, "ward-doctor")


# ── DEF-021: a merge asked by another system is reviewed, never applied ───────


def _request(client, surviving="REQ-A", retired="REQ-B", headers=None):
    return client.post("/api/matching/requests", headers=headers, json={
        "surviving_mrn": surviving, "retired_mrn": retired, "requested_by": "EHR"})


def _two(client, **second):
    """Two patients that the matcher alone would not bring together."""
    a = _new(client, firstname="Jane", lastname="Doe", mrn="REQ-A")
    b = _new(client, **{"firstname": "Karim", "lastname": "Haddad",
                        "birthdate": "1955-06-07", "mrn": "REQ-B", **second})
    return a, b


def test_requested_merge_waits_for_a_person(client, monkeypatch):
    import bus
    a, b = _two(client)
    events = []
    monkeypatch.setattr(bus, "publish", lambda t, p, **_: events.append(t))

    r = _request(client)

    assert (r.status_code, r.json()["status"]) == (201, "pending"), r.text
    assert _active(client) == {"REQ-A", "REQ-B"}
    assert events == []
    (cand,) = client.get("/api/matching/candidates").json()
    assert cand["requested_by"] == "EHR"
    assert cand["requested_survivor"] == a["id"]
    assert cand["score"] < 0.75  # the reviewer sees that they look different
    (entry,) = client.get("/api/audit?action=merge-requested").json()
    assert entry["master_id"] == a["id"]

    assert _resolve(client, cand["id"], surviving_id=a["id"]).status_code == 200
    assert _active(client) == {"REQ-A"}


def test_requested_pairs_come_first(client):
    _pair(client, "SCAN")
    _two(client)
    _request(client)
    first, second = client.get("/api/matching/candidates").json()
    assert first["requested_by"] == "EHR" and second["requested_by"] is None
    assert first["score"] < second["score"]


def test_request_joins_the_pair_already_found_by_the_scan(client):
    a, _, cid = _pair(client, "DUP")
    for _ in range(2):  # and asking twice changes nothing
        assert _request(client, "DUP-A", "DUP-B").json()["status"] == "pending"
    (cand,) = client.get("/api/matching/candidates").json()
    assert (cand["id"], cand["requested_survivor"]) == (cid, a["id"])


def test_request_reopens_a_pair_marked_as_different(client):
    """A person decides again, and the earlier decision stays in the audit log."""
    _, _, cid = _pair(client, "AGAIN")
    _resolve(client, cid, "confirmed_no_match")
    _request(client, "AGAIN-A", "AGAIN-B")
    (cand,) = client.get("/api/matching/candidates").json()
    assert (cand["id"], cand["reviewed_by"], cand["reviewedat"]) == (cid, None, None)
    (entry,) = client.get("/api/audit?action=merge-requested").json()
    assert "confirmed_no_match" in entry["details"] and "dev" in entry["details"]


@pytest.mark.parametrize("surviving,retired", [("REQ-A", "REQ-B"), ("REQ-B", "REQ-A")])
def test_request_for_patients_already_merged_changes_nothing(client, surviving, retired):
    a, b = _two(client)
    client.post(f"/api/patients/{a['id']}/merge", json={"merge_id": b["id"]})
    r = _request(client, surviving, retired)
    assert (r.status_code, r.json()["status"]) == (200, "already_merged")
    assert client.get("/api/matching/candidates").json() == []


def test_request_applies_to_the_record_a_patient_was_merged_into(client):
    a, b = _two(client)
    c = _new(client, firstname="Li", lastname="Wei", mrn="REQ-C")
    client.post(f"/api/patients/{c['id']}/merge", json={"merge_id": b["id"]})
    assert _request(client).json()["status"] == "pending"
    (cand,) = client.get("/api/matching/candidates").json()
    assert {cand["mrn_a"], cand["mrn_b"]} == {"REQ-A", "REQ-C"}


@pytest.mark.parametrize("surviving,retired", [("REQ-A", "NOBODY"), ("NOBODY", "REQ-A")])
def test_request_for_an_unknown_patient_is_refused(client, surviving, retired):
    _two(client)
    assert _request(client, surviving, retired).status_code == 404
    assert client.get("/api/matching/candidates").json() == []


def test_a_request_survives_the_merge_of_one_of_its_patients(client):
    """The pair moves to the surviving record with what was asked."""
    a, b = _two(client)
    c = _new(client, firstname="Li", lastname="Wei", mrn="REQ-C")
    _request(client)
    client.post(f"/api/patients/{c['id']}/merge", json={"merge_id": a["id"]})
    (cand,) = client.get("/api/matching/candidates").json()
    assert {cand["mrn_a"], cand["mrn_b"]} == {"REQ-B", "REQ-C"}
    assert (cand["requested_by"], cand["requested_survivor"]) == ("EHR", c["id"])


def test_a_request_is_not_lost_when_it_joins_a_pair_marked_as_different(client):
    a, b = _two(client)
    c = _new(client, firstname="Karim", lastname="Haddad", birthdate="1955-06-07", mrn="REQ-C")
    client.post("/api/matching/run")
    (bc,) = client.get("/api/matching/candidates").json()
    _resolve(client, bc["id"], "confirmed_no_match")
    _request(client, "REQ-A", "REQ-B")
    client.post(f"/api/patients/{c['id']}/merge", json={"merge_id": a["id"]})
    (cand,) = client.get("/api/matching/candidates").json()
    assert (cand["id"], cand["requested_by"]) == (bc["id"], "EHR")


@pytest.mark.parametrize("roles,expected", [
    (["internal-sync"], 201), (["clinician"], 403), (["patient"], 403)])
def test_staff_cannot_request_merges(real_auth, roles, expected):
    _two(real_auth)
    r = _request(real_auth, headers=harness.auth_header(roles, username="hl7"))
    assert r.status_code == expected
    assert _active(real_auth) == {"REQ-A", "REQ-B"}
