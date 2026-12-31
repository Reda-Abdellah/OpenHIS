import asyncio
import logging
import httpx as _httpx

import os
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, StringConstraints
from typing import Annotated, Optional
from database import get_db, rows_to_list, row_to_dict
from openhis_sdk.auth import require_roles

log = logging.getLogger("ris.reports")

router = APIRouter(prefix="/api/reports", tags=["reports"])

POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))

# Statuses a client may set. ADDENDUM is only reached through add_addendum().
VALID_STATUSES = {"DRAFT", "PRELIMINARY", "FINAL"}
# Once in one of these, the report text never changes again.
LOCKED_STATUSES = {"FINAL", "ADDENDUM"}

_LIST_SQL = """SELECT r.id, r.order_id, r.status AS report_status, r.radiologist,
       r.updated_at AS report_updated, o.accession_number, o.modality,
       p.patient_name, p.mrn
FROM reports r
JOIN orders   o ON o.id = r.order_id
JOIN patients p ON p.id = o.patient_id
"""

_FULL_SQL = """SELECT r.*, o.accession_number, o.modality, o.exam, o.body_part, o.priority,
       o.status AS order_status, o.clinical_info, o.requesting_physician,
       o.scheduled_date, o.openmrs_order_id, p.patient_name, p.mrn,
       p.birth_date, p.sex,
       EXISTS (SELECT 1 FROM hub_notifications n
               WHERE n.report_id = r.id AND n.delivered_at IS NULL
                 AND n.attempts > 0) AS hub_delivery_failing
FROM reports r
JOIN orders   o ON o.id = r.order_id
JOIN patients p ON p.id = o.patient_id
"""

# No `radiologist` field: the author is the authenticated user (_signature).
class ReportCreate(BaseModel):
    order_id       : int
    technique      : Optional[str] = None
    findings       : Optional[str] = None
    impression     : Optional[str] = None
    recommendation : Optional[str] = None
    status         : Optional[str] = "DRAFT"

class ReportUpdate(BaseModel):
    technique      : Optional[str] = None
    findings       : Optional[str] = None
    impression     : Optional[str] = None
    recommendation : Optional[str] = None
    status         : Optional[str] = None

class AddendumCreate(BaseModel):
    text : Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _signature(claims: dict) -> str:
    """Author as shown on the report. The login is kept next to the display
    name because the latter is neither unique nor fixed."""
    login = claims.get("preferred_username") or claims["sub"]
    name = claims.get("name")
    return f"{name} ({login})" if name and name != login else login


def _full_report(db, where: str, value: int) -> Optional[dict]:
    """Full report. Addenda are listed in `addenda` and also appended to
    `impression`, so that whoever reads only the impression sees them."""
    report = row_to_dict(db.execute(_FULL_SQL + where, (value,)).fetchone())
    if report:
        report["addenda"] = rows_to_list(db.execute(
            "SELECT author, text, created_at FROM report_addenda WHERE report_id=? ORDER BY id",
            (report["id"],),
        ).fetchall())
        for a in report["addenda"]:
            report["impression"] = (
                f"{report['impression'] or ''}\n\n"
                f"--- ADDENDUM {a['created_at'][:16]} UTC - {a['author']} ---\n{a['text']}"
            )
    return report


def _finalize(db, report_id: int, order_id: int, signature: str) -> None:
    """The one place where a report becomes FINAL, whichever route asked for it."""
    db.execute(
        """UPDATE reports SET status='FINAL', radiologist=?,
           finalized_at=datetime('now'), updated_at=datetime('now') WHERE id=?""",
        (signature, report_id),
    )
    db.execute(
        """UPDATE orders SET status='COMPLETED',
           updated_at=datetime('now') WHERE id=?""",
        (order_id,),
    )
    _queue_notification(db, report_id)


def _queue_notification(db, report_id: int) -> None:
    """Record, in the caller's transaction, that the hub must be told about
    this report. deliver_pending() sends it."""
    db.execute("INSERT INTO hub_notifications (report_id) VALUES (?)", (report_id,))


@router.get("", dependencies=[Depends(require_roles("radiologist", "clinician", "admin"))])
def list_reports(status: str = ""):
    sql, params = _LIST_SQL, []
    if status:
        sql += " WHERE r.status=?"; params = [status]
    sql += " ORDER BY r.updated_at DESC"
    with get_db() as db:
        return rows_to_list(db.execute(sql, params).fetchall())


# internal-sync: the integration-hub reads the report back once notified.
_can_read_report = Depends(require_roles("radiologist", "clinician", "admin", "internal-sync"))


@router.get("/{report_id}", dependencies=[_can_read_report])
def get_report(report_id: int):
    with get_db() as db:
        report = _full_report(db, "WHERE r.id=?", report_id)
    if not report:
        raise HTTPException(404, "Report not found")
    return report


@router.get("/order/{order_id}", dependencies=[_can_read_report])
def get_by_order(order_id: int):
    with get_db() as db:
        report = _full_report(db, "WHERE r.order_id=?", order_id)
    if not report:
        raise HTTPException(404, "No report for this order yet")
    return report


@router.post("", status_code=201)
def create_report(body: ReportCreate, bg: BackgroundTasks,
                  claims: dict = Depends(require_roles("radiologist"))):
    if body.status and body.status not in VALID_STATUSES:
        raise HTTPException(422, f"Invalid status. Use: {VALID_STATUSES}")
    with get_db() as db:
        # verify order exists
        if not db.execute("SELECT 1 FROM orders WHERE id=?", (body.order_id,)).fetchone():
            raise HTTPException(404, f"Order {body.order_id} not found")
        # only one report per order
        if db.execute("SELECT 1 FROM reports WHERE order_id=?", (body.order_id,)).fetchone():
            raise HTTPException(409, "Report already exists — use PUT to update")

        cur = db.execute(
            """INSERT INTO reports
               (order_id, radiologist, technique, findings,
                impression, recommendation, status)
               VALUES (?,?,?,?,?,?,?)""",
            (body.order_id, _signature(claims), body.technique,
             body.findings, body.impression, body.recommendation,
             body.status or "DRAFT"),
        )
        rid = cur.lastrowid
        if body.status == "FINAL":
            _finalize(db, rid, body.order_id, _signature(claims))
            bg.add_task(deliver_pending)
        return _full_report(db, "WHERE r.id=?", rid)


@router.put("/{report_id}")
def update_report(report_id: int, body: ReportUpdate, bg: BackgroundTasks,
                  claims: dict = Depends(require_roles("radiologist"))):
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update")

    set_parts = [f"{k}=?" for k in updates]
    set_parts.append("updated_at=datetime('now')")
    params = list(updates.values()) + [report_id]

    with get_db() as db:
        # Take the write lock before reading the status: a save racing with a
        # finalisation must not land on the final text.
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT order_id, status FROM reports WHERE id=?", (report_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(404, "Report not found")
        if existing["status"] in LOCKED_STATUSES:
            raise HTTPException(
                409, "A final report cannot be changed - add an addendum instead")
        if "status" in updates and updates["status"] not in VALID_STATUSES:
            raise HTTPException(422, f"Invalid status. Use: {VALID_STATUSES}")

        db.execute(
            f"UPDATE reports SET {', '.join(set_parts)} WHERE id=?", params
        )

        if updates.get("status") == "FINAL":
            _finalize(db, report_id, existing["order_id"], _signature(claims))
            bg.add_task(deliver_pending)

        return _full_report(db, "WHERE r.id=?", report_id)


@router.post("/{report_id}/addendum", status_code=201)
def add_addendum(report_id: int, body: AddendumCreate, bg: BackgroundTasks,
                 claims: dict = Depends(require_roles("radiologist"))):
    """Correct or complete a final report without touching its original text."""
    with get_db() as db:
        existing = db.execute(
            "SELECT status FROM reports WHERE id=?", (report_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(404, "Report not found")
        if existing["status"] not in LOCKED_STATUSES:
            raise HTTPException(409, "Only a final report can receive an addendum")
        db.execute(
            "INSERT INTO report_addenda (report_id, author, text) VALUES (?,?,?)",
            (report_id, _signature(claims), body.text),
        )
        db.execute(
            "UPDATE reports SET status='ADDENDUM', updated_at=datetime('now') WHERE id=?",
            (report_id,),
        )
        _queue_notification(db, report_id)
        bg.add_task(deliver_pending)
        return _full_report(db, "WHERE r.id=?", report_id)


async def _notify_fhir_report(report_id: int, order_id: int) -> None:
    """One delivery attempt. Raises unless the hub accepts the notification."""
    from sa_token import get_service_token
    token = await get_service_token()
    async with _httpx.AsyncClient(timeout=3) as c:
        r = await c.post(
            f"{os.environ['FHIR_BRIDGE_URL']}/api/events/report-final",
            json={"report_id": report_id, "order_id": order_id},
            headers={"Authorization": f"Bearer {token}"},
        )
        r.raise_for_status()


_delivery_lock = asyncio.Lock()


async def deliver_pending() -> None:
    """Send the stored notifications the hub has not accepted yet.

    Runs right after a finalisation or an addendum, and on every cycle of
    delivery_loop() until the hub answers 2xx. The hub
    reads the current report when notified, so one call covers every
    notification stored for that report so far.
    """
    if not os.environ.get("FHIR_BRIDGE_URL"):
        return
    async with _delivery_lock:   # the loop and a request must not send the same row
        with get_db() as db:
            pending = db.execute(
                """SELECT n.report_id, r.order_id, MAX(n.id) AS last_id,
                          MAX(n.attempts) + 1 AS attempt
                   FROM hub_notifications n JOIN reports r ON r.id = n.report_id
                   WHERE n.delivered_at IS NULL
                   GROUP BY n.report_id ORDER BY last_id"""
            ).fetchall()
        for n in pending:
            error = None
            try:
                await _notify_fhir_report(n["report_id"], n["order_id"])
            except Exception as exc:
                error = exc
                log.error("Hub not notified of report %d (attempt %d, will retry): %s: %s",
                          n["report_id"], n["attempt"], type(exc).__name__, exc)
            with get_db() as db:
                db.execute(
                    """UPDATE hub_notifications
                       SET attempts=?, last_error=?,
                           delivered_at=CASE WHEN ? THEN datetime('now') END
                       WHERE report_id=? AND id<=? AND delivered_at IS NULL""",
                    (n["attempt"], error and f"{type(error).__name__}: {error}",
                     error is None, n["report_id"], n["last_id"]),
                )
            if isinstance(error, _httpx.TransportError):
                break   # hub or Keycloak unreachable: the others would fail too


async def delivery_loop() -> None:
    """Background task: retry the notifications the hub has not accepted."""
    while True:
        try:
            await deliver_pending()
        except Exception as exc:
            log.error("Report notification retry error: %s", exc)
        await asyncio.sleep(POLL_INTERVAL_S)


def pending_notifications() -> int:
    """Number of reports the hub still has to be told about."""
    with get_db() as db:
        return db.execute(
            "SELECT COUNT(DISTINCT report_id) FROM hub_notifications WHERE delivered_at IS NULL"
        ).fetchone()[0]
