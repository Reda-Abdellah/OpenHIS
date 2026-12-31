"""
HTTP-level tests for services/mpi/routers/patients.py.

Coverage matrix (one test per feature claim):

  POST /api/patients
    - 201 + body on happy path
    - 409 on MRN conflict
    - audit_log row "created" inserted

  GET /api/patients
    - filter by status (default 'active' excludes merged)
    - filter by free-text q (firstname/lastname/mrn), case- and
      accent-insensitive, `%` and `_` being ordinary characters (DEF-023)
    - empty list when no rows

  GET /api/patients/lookup
    - by mrn
    - by system+system_id (cross-reference)
    - by name+birthdate, exact after normalisation (DEF-023)
    - 404 when nothing matches

  GET /api/patients/{id}
    - returns patient with cross_references and audit included
    - 404 when missing

  PATCH /api/patients/{id}
    - 200 + only the supplied fields are updated; others preserved
    - 400 when no fields supplied
    - 404 when missing
    - 409 when patient is merged
    - audit_log row "updated" inserted

  POST /api/patients/{id}/merge
    - transfers cross-references to the surviving record
    - drops xrefs that would conflict with surviving xrefs
    - marks the merged record as status='merged' with merged_into=<survivor>
    - resolves any pending match_candidates between the pair to confirmed_match
    - 400 when merge_id missing or equals pid
    - 404 when either record is missing or not active
    - audit_log row "merged" inserted

DEV_MODE=true (set in tests/conftest.py) bypasses JWT, so we don't repeat
auth-enforcement tests here — those belong in integration-against-Keycloak.
"""
import uuid
import pytest


# ── helpers ───────────────────────────────────────────────────────────────────

def _create(client, **overrides):
    body = {
        "mrn": f"MRN-{uuid.uuid4().hex[:8]}",
        "firstname": "Alice",
        "lastname": "Doe",
        "birthdate": "1980-01-01",
        "sex": "F",
    }
    body.update(overrides)
    r = client.post("/api/patients", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ── POST /api/patients ────────────────────────────────────────────────────────


def test_create_patient_returns_201_and_persisted_row(client):
    r = client.post("/api/patients", json={
        "mrn": "MRN-CREATE-1",
        "firstname": "Alice", "lastname": "Doe",
        "birthdate": "1980-01-01", "sex": "F",
    })
    assert r.status_code == 201
    body = r.json()
    assert body["mrn"] == "MRN-CREATE-1"
    assert body["firstname"] == "Alice"
    assert body["status"] == "active"
    assert body["id"]


def test_create_patient_duplicate_mrn_returns_409(client):
    _create(client, mrn="MRN-DUP")
    r = client.post("/api/patients", json={
        "mrn": "MRN-DUP", "firstname": "X", "lastname": "Y",
    })
    assert r.status_code == 409


def test_create_patient_writes_audit_row(client):
    p = _create(client, mrn="MRN-AUDIT-CREATE")
    audit = client.get(f"/api/audit?master_id={p['id']}").json()
    actions = [row["action"] for row in audit]
    assert "created" in actions


# ── GET /api/patients (list) ──────────────────────────────────────────────────


def test_list_patients_empty(client):
    assert client.get("/api/patients").json() == []


def test_list_patients_default_status_excludes_merged(client, db):
    p1 = _create(client, mrn="LIST-1", lastname="Aaa")
    p2 = _create(client, mrn="LIST-2", lastname="Bbb")
    # Mark p2 as merged directly to test the filter
    with db() as conn:
        conn.execute(
            "UPDATE master_patients SET status='merged', merged_into=? WHERE id=?",
            (p1["id"], p2["id"]),
        )
    rows = client.get("/api/patients").json()
    ids = [r["id"] for r in rows]
    assert p1["id"] in ids
    assert p2["id"] not in ids


def test_list_patients_q_filters_by_name_or_mrn(client):
    _create(client, mrn="QFIND-1", firstname="Zelda",  lastname="Nintendo")
    _create(client, mrn="QFIND-2", firstname="Mario",  lastname="Nintendo")
    _create(client, mrn="OTHER-3", firstname="Sonic",  lastname="Sega")

    by_first = client.get("/api/patients?q=Zelda").json()
    assert {r["mrn"] for r in by_first} == {"QFIND-1"}

    by_last = client.get("/api/patients?q=Nintendo").json()
    assert {r["mrn"] for r in by_last} == {"QFIND-1", "QFIND-2"}

    by_mrn = client.get("/api/patients?q=OTHER").json()
    assert {r["mrn"] for r in by_mrn} == {"OTHER-3"}


@pytest.fixture
def people(client, db):
    """Rows written straight to the table, as on a database that predates the fix."""
    with db() as conn:
        for mrn, first, last in (
            ("P-1", "Zoé", "Dupont"),
            ("P-2", "Marie-Claire", "Ben Ali"),
            ("P-3", "Anna", "Martin"),
            ("P-4", "Jean", "Lebœuf"),
            ("P_5", "Søren", "O'Brien"),
            ("P-6", "أحمد", "بن عيسى"),
        ):
            conn.execute(
                "INSERT INTO master_patients(id,mrn,firstname,lastname,birthdate)"
                " VALUES(?,?,?,?,'1990-05-05')", (str(uuid.uuid4()), mrn, first, last))
    return client


@pytest.mark.parametrize("typed,found", [
    ("Dupont", {"P-1"}), ("dupont", {"P-1"}), ("DUPONT", {"P-1"}), ("upon", {"P-1"}),
    ("zoe", {"P-1"}), ("ZOÉ", {"P-1"}), ("Zoe\u0301", {"P-1"}),    # decomposed accent
    ("zoe dupont", {"P-1"}), ("Dupont  Zoé", {"P-1"}),             # full name, any order
    ("zoe martin", set()),                                         # two different people
    ("benali", {"P-2"}), ("ben-ali", {"P-2"}), ("marie claire", {"P-2"}),
    ("leboeuf", {"P-4"}), ("soren", {"P_5"}), ("obrien", {"P_5"}), ("O’Brien", {"P_5"}),
    ("p-3", {"P-3"}),
    ("%", set()), ("_", {"P_5"}), ("D_pont", set()), ("Dup%", set()), ("p_5", {"P_5"}),
    ("\\", set()), ("-", set()),
    (" ", {"P-1", "P-2", "P-3", "P-4", "P_5", "P-6"}),             # nothing typed
    ("احمد", {"P-6"}), ("بنعيسي", {"P-6"}), ("أَحْمَد بن عيسى", {"P-6"}), ("حمدان", set()),
])
def test_search_finds_the_name_however_it_is_typed(people, typed, found):
    rows = people.get("/api/patients", params={"q": typed}).json()
    assert {r["mrn"] for r in rows} == found


def test_search_still_filters_on_status(client):
    a = _create(client, mrn="ST-1", lastname="Dupont")
    b = _create(client, mrn="ST-2", lastname="Dupont")
    client.post(f"/api/patients/{a['id']}/merge", json={"merge_id": b["id"]})

    def search(status):
        rows = client.get("/api/patients", params={"q": "dupont", "status": status}).json()
        return {r["mrn"] for r in rows}
    assert search("active") == {"ST-1"}
    assert search("merged") == {"ST-2"}
    assert search("") == {"ST-1", "ST-2"}


# ── GET /api/patients/lookup ──────────────────────────────────────────────────


def _lookup(client, firstname, lastname, birthdate="1990-05-05"):
    r = client.get("/api/patients/lookup", params={
        "firstname": firstname, "lastname": lastname, "birthdate": birthdate})
    return r.json()["mrn"] if r.status_code == 200 else r.status_code


@pytest.mark.parametrize("first,last,expected", [
    ("Anna", "Martin", "P-3"), ("ANNA", "martin", "P-3"),
    ("Zoe", "dupont", "P-1"), ("marie claire", "BenAli", "P-2"),
    ("احمد", "بن عيسي", "P-6"), ("احمد", "عيسى", 404),
    # A part of a name is not the name: these returned another patient.
    ("An", "Mar", 404), ("Anna", "Mart", 404), ("nna", "Martin", 404),
    ("%", "%", 404), ("Ann_", "Martin", 404),
])
def test_lookup_by_name_is_exact_after_normalisation(people, first, last, expected):
    assert _lookup(people, first, last) == expected


def test_lookup_never_matches_on_an_empty_name(client):
    _create(client, mrn="NONAME", firstname="", lastname="", birthdate="1990-05-05")
    assert _lookup(client, "-", "-") == 404


def test_lookup_by_mrn(client):
    p = _create(client, mrn="LOOK-MRN-1")
    r = client.get("/api/patients/lookup?mrn=LOOK-MRN-1")
    assert r.status_code == 200
    assert r.json()["id"] == p["id"]


def test_lookup_by_xref(client):
    p = _create(client, mrn="LOOK-XREF-1")
    client.post("/api/crossref", json={
        "master_id": p["id"], "system": "openmrs", "system_id": "omrs-look-1",
    })
    r = client.get("/api/patients/lookup?system=openmrs&system_id=omrs-look-1")
    assert r.status_code == 200
    assert r.json()["id"] == p["id"]


def test_lookup_by_name_and_birthdate(client):
    p = _create(client, mrn="LOOK-NB-1", firstname="Olivia",
                lastname="Brennan", birthdate="1975-03-22")
    r = client.get(
        "/api/patients/lookup"
        "?firstname=Olivia&lastname=Brennan&birthdate=1975-03-22"
    )
    assert r.status_code == 200
    assert r.json()["id"] == p["id"]


def test_lookup_returns_404_when_no_match(client):
    r = client.get("/api/patients/lookup?mrn=DOES-NOT-EXIST")
    assert r.status_code == 404


def test_lookup_excludes_merged_for_mrn(client, db):
    """An archived (merged) record must not be returned by an MRN lookup."""
    p = _create(client, mrn="LOOK-MERGED")
    with db() as conn:
        conn.execute(
            "UPDATE master_patients SET status='merged' WHERE id=?", (p["id"],)
        )
    r = client.get("/api/patients/lookup?mrn=LOOK-MERGED")
    assert r.status_code == 404


# ── GET /api/patients/{id} ────────────────────────────────────────────────────


def test_get_patient_includes_xrefs_and_audit(client):
    p = _create(client, mrn="GET-1")
    client.post("/api/crossref", json={
        "master_id": p["id"], "system": "openmrs", "system_id": "omrs-get-1",
    })
    r = client.get(f"/api/patients/{p['id']}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == p["id"]
    assert body["cross_references"]
    assert body["cross_references"][0]["system"] == "openmrs"
    assert any(a["action"] == "created" for a in body["audit"])


def test_get_patient_missing_returns_404(client):
    r = client.get(f"/api/patients/{uuid.uuid4()}")
    assert r.status_code == 404


# ── PATCH /api/patients/{id} ──────────────────────────────────────────────────


def test_update_patient_only_supplied_fields_change(client):
    p = _create(client, mrn="PATCH-1", firstname="Old", lastname="Name")
    r = client.patch(f"/api/patients/{p['id']}", json={"firstname": "New"})
    assert r.status_code == 200
    body = r.json()
    assert body["firstname"] == "New"
    assert body["lastname"] == "Name"  # untouched


def test_update_patient_no_fields_returns_400(client):
    p = _create(client, mrn="PATCH-EMPTY")
    r = client.patch(f"/api/patients/{p['id']}", json={})
    assert r.status_code == 400


def test_update_patient_missing_returns_404(client):
    r = client.patch(f"/api/patients/{uuid.uuid4()}", json={"firstname": "X"})
    assert r.status_code == 404


def test_update_patient_merged_returns_409(client, db):
    p = _create(client, mrn="PATCH-MERGED")
    with db() as conn:
        conn.execute(
            "UPDATE master_patients SET status='merged' WHERE id=?", (p["id"],)
        )
    r = client.patch(f"/api/patients/{p['id']}", json={"firstname": "X"})
    assert r.status_code == 409


def test_update_patient_writes_audit_row(client):
    p = _create(client, mrn="PATCH-AUDIT")
    client.patch(f"/api/patients/{p['id']}", json={"firstname": "Z"})
    audit = client.get(f"/api/audit?master_id={p['id']}").json()
    assert any(row["action"] == "updated" for row in audit)


# ── POST /api/patients/{id}/merge ─────────────────────────────────────────────


def test_merge_transfers_crossrefs_to_survivor(client):
    survivor = _create(client, mrn="MERGE-SURV")
    duplicate = _create(client, mrn="MERGE-DUP")

    client.post("/api/crossref", json={
        "master_id": duplicate["id"], "system": "openmrs", "system_id": "omrs-dup",
    })
    client.post("/api/crossref", json={
        "master_id": duplicate["id"], "system": "openelis", "system_id": "oe-dup",
    })

    r = client.post(f"/api/patients/{survivor['id']}/merge",
                    json={"merge_id": duplicate["id"]})
    assert r.status_code == 200

    xrefs = client.get(f"/api/crossref?master_id={survivor['id']}").json()
    pairs = {(x["system"], x["system_id"]) for x in xrefs}
    assert pairs == {("openmrs", "omrs-dup"), ("openelis", "oe-dup")}


def test_the_old_number_leads_to_the_record_that_was_kept(client):
    """DEF-122: the card of a merged patient looked like the one of a new patient."""
    first, second, kept = (_create(client, mrn=f"CARD-{n}", firstname="Awa", lastname="Sow") for n in "ABC")
    for old, new in ((first, second), (second, kept)):
        r = client.post(f"/api/patients/{new['id']}/merge", json={"merge_id": old["id"]})
        assert r.status_code == 200, r.text
    for card in ("CARD-A", "CARD-B", "CARD-C"):
        assert client.get("/api/patients/lookup", params={"mrn": card}).json()["id"] == kept["id"]
        assert [p["id"] for p in client.get("/api/patients", params={"q": card}).json()] == [kept["id"]]
        found = client.get("/fhir/Patient", params={"identifier": card}).json()
        assert [e["resource"]["id"] for e in found["entry"]] == [kept["id"]]
    assert client.get("/api/patients/lookup", params={"mrn": "CARD-Z"}).status_code == 404


def test_merge_drops_conflicting_xrefs(client):
    """If both records hold (system, system_id), survivor's wins; duplicate's drops."""
    survivor = _create(client, mrn="CONF-SURV")
    duplicate = _create(client, mrn="CONF-DUP")

    # Same (system, system_id) on both — duplicate's row must be deleted, not moved.
    client.post("/api/crossref", json={
        "master_id": survivor["id"], "system": "openmrs", "system_id": "omrs-dup-key",
    })
    client.post("/api/crossref", json={
        "master_id": duplicate["id"], "system": "openmrs", "system_id": "omrs-dup-key",
    })

    r = client.post(f"/api/patients/{survivor['id']}/merge",
                    json={"merge_id": duplicate["id"]})
    assert r.status_code == 200
    survivor_xrefs = client.get(f"/api/crossref?master_id={survivor['id']}").json()
    assert len(survivor_xrefs) == 1
    assert survivor_xrefs[0]["system_id"] == "omrs-dup-key"


def test_merge_marks_duplicate_merged_with_pointer(client, db):
    survivor = _create(client, mrn="POINT-SURV")
    duplicate = _create(client, mrn="POINT-DUP")
    client.post(f"/api/patients/{survivor['id']}/merge",
                json={"merge_id": duplicate["id"]})
    with db() as conn:
        row = conn.execute(
            "SELECT status, merged_into FROM master_patients WHERE id=?",
            (duplicate["id"],),
        ).fetchone()
    assert row["status"] == "merged"
    assert row["merged_into"] == survivor["id"]


def test_merge_resolves_pending_match_candidate_between_pair(client, db):
    """A pending match between the pair should auto-resolve to confirmed_match."""
    survivor = _create(client, mrn="MC-SURV")
    duplicate = _create(client, mrn="MC-DUP")

    a, b = sorted([survivor["id"], duplicate["id"]])
    with db() as conn:
        conn.execute(
            "INSERT INTO match_candidates(master_id_a,master_id_b,score)"
            " VALUES(?,?,?)",
            (a, b, 0.85),
        )

    client.post(f"/api/patients/{survivor['id']}/merge",
                json={"merge_id": duplicate["id"]})

    with db() as conn:
        row = conn.execute(
            "SELECT status FROM match_candidates WHERE master_id_a=? AND master_id_b=?",
            (a, b),
        ).fetchone()
    assert row["status"] == "confirmed_match"


def test_merge_missing_merge_id_returns_400(client):
    p = _create(client, mrn="MERGE-400-A")
    r = client.post(f"/api/patients/{p['id']}/merge", json={})
    assert r.status_code == 400


def test_merge_self_returns_400(client):
    p = _create(client, mrn="MERGE-SELF")
    r = client.post(f"/api/patients/{p['id']}/merge", json={"merge_id": p["id"]})
    assert r.status_code == 400


def test_merge_unknown_survivor_returns_404(client):
    duplicate = _create(client, mrn="MERGE-404-DUP")
    r = client.post(f"/api/patients/{uuid.uuid4()}/merge",
                    json={"merge_id": duplicate["id"]})
    assert r.status_code == 404


def test_merge_unknown_duplicate_returns_404(client):
    survivor = _create(client, mrn="MERGE-404-SURV")
    r = client.post(f"/api/patients/{survivor['id']}/merge",
                    json={"merge_id": str(uuid.uuid4())})
    assert r.status_code == 404


def test_merge_writes_audit_row(client):
    survivor = _create(client, mrn="MERGE-AUDIT-SURV")
    duplicate = _create(client, mrn="MERGE-AUDIT-DUP")
    client.post(f"/api/patients/{survivor['id']}/merge",
                json={"merge_id": duplicate["id"]})
    audit = client.get(f"/api/audit?master_id={survivor['id']}").json()
    assert any(row["action"] == "merged" for row in audit)
