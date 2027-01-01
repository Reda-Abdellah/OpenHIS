import datetime
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from database import get_db, rows_to_list
from matcher import MATCH_THRESHOLD, compute_match_score, find_candidates
from openhis_sdk.auth import require_roles
from routers.patients import merge_records, publish_patient_merged, surviving_record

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
               ORDER BY mc.requested_by IS NULL, mc.score DESC, mc.createdat DESC""",
            (status,)
        ).fetchall()
    return rows_to_list(rows)


@router.post("/run", dependencies=[Depends(require_roles("clinician", "admin"))])
def run_matching():
    """Scan all active patients and create match_candidates above threshold."""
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


class MergeRequest(BaseModel):
    surviving_mrn: str
    retired_mrn:   str
    requested_by:  str   # the application that asks, shown to the reviewer


def propose_merge(db, survivor: dict, retired: dict, requested_by: str, performed_by: str) -> int:
    """
    Another system says that two patients are one. Merges nothing: the pair goes
    to the review queue, where a person decides. A pair that was marked as
    different goes back to the queue, and the audit log keeps who had decided.
    """
    pair = (min(survivor["id"], retired["id"]), max(survivor["id"], retired["id"]))
    before = db.execute(
        "SELECT * FROM match_candidates WHERE master_id_a=? AND master_id_b=? "
        "AND status<>'pending'", pair
    ).fetchone()
    cid = db.execute(
        "INSERT INTO match_candidates"
        "(master_id_a,master_id_b,score,requested_by,requested_survivor) VALUES(?,?,?,?,?)"
        " ON CONFLICT(master_id_a,master_id_b) DO UPDATE SET status='pending',"
        " reviewed_by=NULL, reviewedat=NULL,"
        " requested_by=excluded.requested_by, requested_survivor=excluded.requested_survivor"
        " RETURNING id",
        (*pair, compute_match_score(survivor, retired), requested_by, survivor["id"])
    ).fetchone()["id"]
    details = f"{requested_by} asks to merge {retired['id']} into {survivor['id']}"
    if before:
        details += (f"; reopened, was {before['status']} by {before['reviewed_by']}"
                    f" on {before['reviewedat']}")
    db.execute(
        "INSERT INTO audit_log(master_id,action,performed_by,details) VALUES(?,?,?,?)",
        (survivor["id"], "merge-requested", performed_by, details)
    )
    return cid


@router.post("/requests", status_code=201)
def request_merge(
    body: MergeRequest, response: Response,
    claims: dict = Depends(require_roles("internal-sync", "admin")),
):
    """An HL7 ADT^A40 says that two patients are one: see propose_merge()."""
    with get_db() as db:
        survivor = surviving_record(db, body.surviving_mrn)
        retired  = surviving_record(db, body.retired_mrn)
        if not survivor or not retired:
            raise HTTPException(404, "Unknown patient: both must be in the MPI")
        if survivor["id"] == retired["id"]:
            response.status_code = 200
            return {"status": "already_merged"}
        cid = propose_merge(db, survivor, retired, body.requested_by,
                            claims.get("preferred_username", "unknown"))
    return {"status": "pending", "id": cid}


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
    merged = None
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
            merged = merge_records(db, survivor_id, merge_id, reviewed_by)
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
    if merged:
        # Transaction committed on `with` exit — surviving record is the master.
        publish_patient_merged(*merged)
    return {"id": cid, "decision": decision, "reviewed_by": reviewed_by}
