import datetime
from fastapi import APIRouter, Depends, HTTPException
from database import get_db, rows_to_list, row_to_dict
from matcher import MATCH_THRESHOLD, find_candidates
from openhis_sdk.auth import require_roles
from routers.patients import merge_records, publish_patient_synced

router = APIRouter(prefix="/api/matching", tags=["matching"])

_THRESHOLD = MATCH_THRESHOLD


@router.get("/candidates", dependencies=[Depends(require_roles("clinician", "admin"))])
def list_candidates(status: str = "pending"):
    with get_db() as db:
        rows = db.execute(
            """SELECT mc.*,
                      a.firstname || ' ' || a.lastname AS name_a, a.mrn AS mrn_a,
                      b.firstname || ' ' || b.lastname AS name_b, b.mrn AS mrn_b
               FROM match_candidates mc
               JOIN master_patients a ON a.id = mc.master_id_a
               JOIN master_patients b ON b.id = mc.master_id_b
               WHERE mc.status = ?
               ORDER BY mc.score DESC, mc.createdat DESC""",
            (status,)
        ).fetchall()
    return rows_to_list(rows)


@router.post("/run", dependencies=[Depends(require_roles("clinician", "admin"))])
def run_matching():
    """Scan all active patients and create match_candidates above threshold."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with get_db() as db:
        patients = rows_to_list(db.execute(
            "SELECT * FROM master_patients WHERE status='active'"
        ).fetchall())
        created = 0
        for p in patients:
            hits = find_candidates(p, patients, threshold=_THRESHOLD)
            for (candidate, score) in hits:
                a_id = min(p["id"], candidate["id"])
                b_id = max(p["id"], candidate["id"])
                cur = db.execute(
                    "INSERT INTO match_candidates(master_id_a,master_id_b,score) VALUES(?,?,?)"
                    " ON CONFLICT DO NOTHING",
                    (a_id, b_id, score)
                )
                created += cur.rowcount
    return {"candidates_created": created, "patients_scanned": len(patients)}


@router.post("/candidates/{cid}/resolve")
def resolve_candidate(
    cid: int, body: dict,
    claims: dict = Depends(require_roles("clinician", "admin")),
):
    """
    Resolve a match candidate.
    body.decision: 'confirmed_match' | 'confirmed_no_match'
    body.surviving_id: required for 'confirmed_match' — the record of the pair
    that is kept; the other one is merged into it. Merging is irreversible and
    needs the admin role, as on POST /api/patients/{id}/merge.
    The reviewer is the authenticated caller.
    """
    decision    = body.get("decision")
    reviewed_by = claims.get("preferred_username", "unknown")
    if decision not in ("confirmed_match", "confirmed_no_match"):
        raise HTTPException(400, "decision must be 'confirmed_match' or 'confirmed_no_match'")
    if decision == "confirmed_match" and "admin" not in claims.get("roles", []):
        raise HTTPException(403, "Merging patient records requires the admin role")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    surviving = None
    with get_db() as db:
        row = db.execute("SELECT * FROM match_candidates WHERE id=?", (cid,)).fetchone()
        if not row:
            raise HTTPException(404, "Candidate not found")
        pair = (row["master_id_a"], row["master_id_b"])
        if decision == "confirmed_match":
            if body.get("surviving_id") not in pair:
                raise HTTPException(
                    400, "surviving_id is required: the id of the record of this pair to keep")
            survivor_id, merge_id = pair if body["surviving_id"] == pair[0] else pair[::-1]
            surviving = merge_records(db, survivor_id, merge_id, reviewed_by)
        else:
            if db.execute(
                "SELECT 1 FROM master_patients WHERE id IN (?,?) AND merged_into IN (?,?)",
                (*pair, *pair)
            ).fetchone():
                raise HTTPException(409, "These records are already merged")
            db.execute(
                "UPDATE match_candidates SET status=?, reviewed_by=?, reviewedat=? WHERE id=?",
                (decision, reviewed_by, now, cid)
            )
    if surviving:
        # Transaction committed on `with` exit — surviving record is the master.
        publish_patient_synced(surviving["id"], surviving["mrn"])
    return {"id": cid, "decision": decision, "reviewed_by": reviewed_by}
