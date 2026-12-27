import datetime
from fastapi import APIRouter, Depends, HTTPException
from typing import Optional
from database import get_db, row_to_dict, rows_to_list
from openhis_sdk.auth import require_roles
import results_out

router = APIRouter(prefix="/api/messages", tags=["messages"], dependencies=[Depends(require_roles(
    "clinician", "radiologist", "lab-tech", "admin", "internal-sync"))])


@router.get("")
def list_messages(
    direction:  Optional[str] = None,
    msg_type:   Optional[str] = None,
    status:     Optional[str] = None,
    limit:      int = 200,
):
    clauses, params = [], []
    if direction: clauses.append("direction=?");  params.append(direction)
    if msg_type:  clauses.append("msg_type=?");   params.append(msg_type)
    if status:    clauses.append("status=?");      params.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with get_db() as db:
        return rows_to_list(db.execute(
            f"SELECT id,direction,msg_type,control_id,sending_app,"
            f"patient_id,patient_name,status,error_msg,created_at "
            f"FROM messages {where} ORDER BY created_at DESC LIMIT ?",
            params
        ).fetchall())


@router.get("/stats")
def get_stats():
    with get_db() as db:
        total    = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        inbound  = db.execute(
            "SELECT COUNT(*) FROM messages WHERE direction='inbound'").fetchone()[0]
        outbound = db.execute(
            "SELECT COUNT(*) FROM messages WHERE direction='outbound'").fetchone()[0]
        errors   = db.execute(
            "SELECT COUNT(*) FROM messages WHERE status='error'").fetchone()[0]
        by_type  = rows_to_list(db.execute(
            "SELECT msg_type, COUNT(*) AS cnt FROM messages "
            "GROUP BY msg_type ORDER BY cnt DESC"
        ).fetchall())
        today    = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
        today_ct = db.execute(
            "SELECT COUNT(*) FROM messages WHERE created_at >= ?", (today,)
        ).fetchone()[0]
    return {
        "total": total, "inbound": inbound, "outbound": outbound,
        "errors": errors, "today": today_ct, "by_type": by_type,
    }


@router.get("/{mid}")
def get_message(mid: int):
    with get_db() as db:
        row = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if not row:
        raise HTTPException(404, "Message not found")
    return row_to_dict(row)


@router.post("/{mid}/resend", dependencies=[Depends(require_roles("admin"))])
def resend(mid: int):
    """Queue again a laboratory result that ended in error."""
    if not results_out.requeue(mid):
        raise HTTPException(409, "Only a laboratory result in error can be sent again")
    return {"status": "pending"}


@router.post("/inbound", status_code=202)
async def receive_inbound(body: dict):
    """Accept a raw HL7 message via REST (non-MLLP path).

    202 means stored: `status` and `ack` tell whether it was handled.
    """
    raw = body.get("raw") or body.get("message", "")
    if not raw or not isinstance(raw, str):
        raise HTTPException(400, "'raw' field required")

    from handlers import receive
    receipt = await receive(raw)
    if receipt.msg_id is None:
        raise HTTPException(503, "Message could not be stored")

    return {
        "status":   "accepted" if receipt.code == "AA" else "error",
        "msg_type": receipt.msg_type,
        "msg_id":   receipt.msg_id,
        "ack":      receipt.ack,
    }
