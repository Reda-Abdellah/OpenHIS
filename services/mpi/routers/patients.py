import datetime
import logging
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
from database import get_db, rows_to_list, row_to_dict, new_id
from matcher import search_key
from jwt_auth import JWTMiddleware  # noqa: F401 — imported for side-effect
from openhis_sdk.auth import require_roles
import bus

log = logging.getLogger("mpi.patients")

router = APIRouter(prefix="/api/patients", tags=["patients"])


def _announce(event_type: str, payload: dict) -> None:
    """Best-effort bus event after a committed REST mutation (DEF-010).

    Called AFTER the `with get_db()` block exits, so consumers can never
    observe an event for an uncommitted (or rolled-back) row. bus.publish
    already swallows Redis errors; the extra guard makes the invariant
    structural — a publish failure must NEVER fail the API request.
    """
    try:
        bus.publish(event_type, payload)
    except Exception:
        log.warning("%s publish failed for %s", event_type, payload.get("master_id"), exc_info=True)


def publish_patient_synced(master_id: str, mrn: str) -> None:
    _announce("patient.synced", {"master_id": master_id, "mrn": mrn, "source": "mpi"})


def publish_patient_merged(surviving: dict, retired: dict) -> None:
    publish_patient_synced(surviving["id"], surviving["mrn"])
    _announce("patient.merged", {
        "surviving_mrn":  surviving["mrn"],
        "deprecated_mrn": retired["mrn"],
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    })


_MP_SQL = """
    SELECT m.*,
           (SELECT string_agg(cr.system || ':' || cr.system_id, ',')
            FROM cross_references cr WHERE cr.master_id = m.id) AS xrefs,
           (SELECT COUNT(*) FROM match_candidates mc
            WHERE (mc.master_id_a = m.id OR mc.master_id_b = m.id)
            AND mc.status = 'pending') AS pending_matches
    FROM master_patients m
"""


class PatientCreate(BaseModel):
    mrn:         str
    firstname:   str
    lastname:    str
    birthdate:   Optional[str] = None
    sex:         Optional[str] = None
    phone:       Optional[str] = None
    address:     Optional[str] = None
    insurance_id: Optional[str] = None


class PatientUpdate(BaseModel):
    firstname:   Optional[str] = None
    lastname:    Optional[str] = None
    birthdate:   Optional[str] = None
    sex:         Optional[str] = None
    phone:       Optional[str] = None
    address:     Optional[str] = None
    insurance_id: Optional[str] = None


def _same_name(a: str, b: str) -> bool:
    return search_key(a) != "" and search_key(a) == search_key(b)


def active_id(db, mrn: str) -> Optional[str]:
    """Id of the active record that has this MRN, or that a record with this MRN was
    merged into: the old card of a patient still leads to them."""
    row = db.execute(
        "WITH RECURSIVE chain AS ("
        " SELECT id, status, merged_into FROM master_patients WHERE mrn=?"
        " UNION SELECT m.id, m.status, m.merged_into FROM master_patients m"
        " JOIN chain c ON m.id = c.merged_into AND c.status <> 'active')"
        " SELECT id FROM chain WHERE status='active'", (mrn,)).fetchone()
    return row["id"] if row else None


def _search_ids(db, q: str, status: Optional[str]) -> list[str]:
    """Ids of the records whose names or MRN contain every word of `q`, and the one
    that the number `q` led to before a merge.

    Compared here rather than in SQL so that search and matching share one
    normalisation: PostgreSQL needs an extension to ignore accents, and none
    covers the Arabic variants.
    """
    words = [k for k in map(search_key, q.split()) if k]
    if not words:
        return []
    rows = db.execute(
        "SELECT id, firstname, lastname, mrn FROM master_patients"
        + (" WHERE status=?" if status else ""),
        (status,) if status else ()
    ).fetchall()
    return [
        r["id"] for r in rows
        if all(any(w in search_key(r[c]) for c in ("firstname", "lastname", "mrn"))
               for w in words)
    ] + [i for i in [active_id(db, q.strip())] if i]


@router.get("", dependencies=[Depends(require_roles("clinician", "radiologist", "lab-tech", "admin"))])
def list_patients(q: Optional[str] = None, status: Optional[str] = "active"):
    clauses, params = [], []
    if status:
        clauses.append("m.status=?"); params.append(status)
    with get_db() as db:
        if q and q.strip():
            clauses.append("m.id = ANY(?)"); params.append(_search_ids(db, q, status))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return rows_to_list(db.execute(
            f"{_MP_SQL} {where} ORDER BY m.lastname, m.firstname", params
        ).fetchall())


@router.get("/lookup", dependencies=[Depends(require_roles("clinician", "radiologist", "lab-tech", "admin"))])
def lookup(
    mrn:          Optional[str] = None,
    system:       Optional[str] = None,
    system_id:    Optional[str] = None,
    firstname:    Optional[str] = None,
    lastname:     Optional[str] = None,
    birthdate:    Optional[str] = None,
):
    """Multi-criteria patient lookup — returns first strong match."""
    with get_db() as db:
        # 1. MRN direct lookup
        if mrn:
            row = db.execute(f"{_MP_SQL} WHERE m.id=?", (active_id(db, mrn),)).fetchone()
            if row:
                return row_to_dict(row)

        # 2. Cross-reference lookup
        if system and system_id:
            xref = db.execute(
                "SELECT master_id FROM cross_references WHERE system=? AND system_id=?",
                (system, system_id)
            ).fetchone()
            if xref:
                row = db.execute(
                    f"{_MP_SQL} WHERE m.id=?", (xref["master_id"],)
                ).fetchone()
                if row:
                    return row_to_dict(row)

        # 3. Name + birthdate lookup — whole names, whatever their case or accents
        if firstname and lastname and birthdate:
            for row in db.execute(
                f"{_MP_SQL} WHERE m.birthdate=? AND m.status='active' "
                "ORDER BY m.createdat, m.id", (birthdate,)
            ).fetchall():
                if _same_name(row["firstname"], firstname) and _same_name(row["lastname"], lastname):
                    return row_to_dict(row)

    raise HTTPException(404, "No matching patient found")


@router.get("/{pid}", dependencies=[Depends(require_roles(
    "clinician", "radiologist", "lab-tech", "admin",
    # internal-sync: the integration-hub's patient.synced consumer resolves
    # the master record before pushing it to OpenELIS (DEF-010).
    "internal-sync"))])
def get_patient(pid: str):
    with get_db() as db:
        row = db.execute(f"{_MP_SQL} WHERE m.id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(404, "Patient not found")
        p = dict(row)
        p["cross_references"] = rows_to_list(db.execute(
            "SELECT * FROM cross_references WHERE master_id=?", (pid,)
        ).fetchall())
        p["audit"] = rows_to_list(db.execute(
            "SELECT * FROM audit_log WHERE master_id=? ORDER BY createdat DESC LIMIT 20",
            (pid,)
        ).fetchall())
    return p


@router.post("", status_code=201, dependencies=[Depends(require_roles("clinician", "admin"))])
def create_patient(body: PatientCreate):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    pid = new_id()
    with get_db() as db:
        if db.execute(
            "SELECT 1 FROM master_patients WHERE mrn=?", (body.mrn,)
        ).fetchone():
            raise HTTPException(409, f"MRN {body.mrn!r} already registered")
        db.execute(
            "INSERT INTO master_patients"
            "(id,mrn,firstname,lastname,birthdate,sex,phone,address,insurance_id,createdat,updatedat) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pid, body.mrn, body.firstname, body.lastname,
             body.birthdate, body.sex, body.phone,
             body.address, body.insurance_id, now, now)
        )
        db.execute(
            "INSERT INTO audit_log(master_id,action,details) VALUES(?,?,?)",
            (pid, "created", f"MRN={body.mrn}")
        )
        created = row_to_dict(db.execute("SELECT * FROM master_patients WHERE id=?", (pid,)).fetchone())
    # Transaction committed on `with` exit — publish only for persisted rows.
    publish_patient_synced(pid, body.mrn)
    return created


@router.patch("/{pid}", dependencies=[Depends(require_roles("clinician", "admin"))])
def update_patient(pid: str, body: PatientUpdate):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with get_db() as db:
        row = db.execute(
            "SELECT status FROM master_patients WHERE id=?", (pid,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Patient not found")
        if dict(row)["status"] in ("merged",):
            raise HTTPException(409, "Cannot update a merged record")
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        if not updates:
            raise HTTPException(400, "No valid fields")
        updates["updatedat"] = now
        sets = ", ".join(f"{k}=?" for k in updates)
        db.execute(
            f"UPDATE master_patients SET {sets} WHERE id=?",
            (*updates.values(), pid)
        )
        db.execute(
            "INSERT INTO audit_log(master_id,action,details) VALUES(?,?,?)",
            (pid, "updated", ", ".join(updates.keys()))
        )
        updated = row_to_dict(db.execute("SELECT * FROM master_patients WHERE id=?", (pid,)).fetchone())
    # Transaction committed on `with` exit — publish only for persisted rows.
    publish_patient_synced(pid, updated["mrn"])
    return updated


def surviving_record(db, mrn: str) -> dict | None:
    """Active master record for `mrn`, following merges. None if unknown.

    Rows are locked so that a merge cannot retire the record while the caller
    works on it. Raises LookupError when the chain of merges loops or leads
    nowhere: an event then ends up in the dead-letter queue, with a reason,
    instead of being attached to a retired record.
    """
    row = db.execute(
        "SELECT * FROM master_patients WHERE mrn = ? FOR UPDATE", (mrn,)
    ).fetchone()
    if row is None:
        return None
    seen = set()
    while row and row["status"] != "active" and row["id"] not in seen:
        seen.add(row["id"])
        row = db.execute(
            "SELECT * FROM master_patients WHERE id = ? FOR UPDATE", (row["merged_into"],)
        ).fetchone()
    if row is None or row["status"] != "active":
        raise LookupError(f"MRN {mrn} was merged but leads to no active record")
    return dict(row)


def merge_records(db, survivor_id: str, merge_id: str, performed_by: str) -> tuple[dict, dict]:
    """Retire `merge_id` into `survivor_id`. Returns (surviving record, retired record).

    The only implementation of a merge: the merge route and the review queue
    both call it, inside the caller's transaction.
    """
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    # Lock both rows, in a fixed order, so that concurrent merges cannot retire
    # two records into each other.
    active = {r["id"]: dict(r) for r in db.execute(
        "SELECT * FROM master_patients WHERE id IN (?,?) AND status='active' "
        "ORDER BY id FOR UPDATE",
        (survivor_id, merge_id)
    ).fetchall()}
    if survivor_id not in active:
        raise HTTPException(404, f"Surviving patient {survivor_id!r} not found or not active")
    if merge_id not in active:
        raise HTTPException(404, f"Patient to merge {merge_id!r} not found or not active")

    # Transfer cross-refs to surviving patient
    xrefs = rows_to_list(db.execute(
        "SELECT * FROM cross_references WHERE master_id=?", (merge_id,)
    ).fetchall())
    for xr in xrefs:
        conflict = db.execute(
            "SELECT 1 FROM cross_references WHERE master_id=? AND system=? AND system_id=?",
            (survivor_id, xr["system"], xr["system_id"])
        ).fetchone()
        if conflict:
            db.execute("DELETE FROM cross_references WHERE id=?", (xr["id"],))
        else:
            db.execute(
                "UPDATE cross_references SET master_id=? WHERE id=?",
                (survivor_id, xr["id"])
            )

    # Mark merged record
    db.execute(
        "UPDATE master_patients SET status='merged', merged_into=?, updatedat=? WHERE id=?",
        (survivor_id, now, merge_id)
    )
    # Resolve any pending match between these two
    db.execute(
        "UPDATE match_candidates SET status='confirmed_match', reviewed_by=?, reviewedat=? "
        "WHERE (master_id_a=? AND master_id_b=?) OR (master_id_a=? AND master_id_b=?)",
        (performed_by, now, survivor_id, merge_id, merge_id, survivor_id)
    )
    # The retired record's other open pairs now concern the survivor. A pair the
    # survivor already has keeps its own row, and any decision made on it, unless
    # another system asked for the merge: a person must answer.
    for c in rows_to_list(db.execute(
        "SELECT * FROM match_candidates WHERE status='pending' "
        "AND (master_id_a=? OR master_id_b=?)", (merge_id, merge_id)
    ).fetchall()):
        other = c["master_id_b"] if c["master_id_a"] == merge_id else c["master_id_a"]
        keep = survivor_id if c["requested_survivor"] == merge_id else c["requested_survivor"]
        db.execute(
            "INSERT INTO match_candidates"
            "(master_id_a,master_id_b,score,requested_by,requested_survivor) VALUES(?,?,?,?,?)"
            " ON CONFLICT(master_id_a,master_id_b) DO UPDATE SET status='pending',"
            " requested_by=excluded.requested_by, requested_survivor=excluded.requested_survivor"
            " WHERE excluded.requested_by IS NOT NULL",
            (min(survivor_id, other), max(survivor_id, other), c["score"], c["requested_by"], keep)
        )
        db.execute("DELETE FROM match_candidates WHERE id=?", (c["id"],))
    db.execute(
        "INSERT INTO audit_log(master_id,action,performed_by,details) VALUES(?,?,?,?)",
        (survivor_id, "merged", performed_by,
         f"merged {merge_id} into {survivor_id}; transferred {len(xrefs)} xrefs")
    )
    return active[survivor_id], active[merge_id]


@router.post("/{pid}/merge")
def merge_patients(pid: str, body: dict, claims: dict = Depends(require_roles("admin"))):
    """Merge `body.merge_id` into `pid` (pid is the surviving record)."""
    merge_id = body.get("merge_id")
    if not merge_id:
        raise HTTPException(400, "merge_id required")
    if merge_id == pid:
        raise HTTPException(400, "Cannot merge a patient with itself")
    with get_db() as db:
        surviving, retired = merge_records(
            db, pid, merge_id, claims.get("preferred_username", "unknown"))
        merged = row_to_dict(db.execute(
            f"{_MP_SQL} WHERE m.id=?", (pid,)
        ).fetchone())
    # Transaction committed on `with` exit — surviving record is the master.
    publish_patient_merged(surviving, retired)
    return merged
