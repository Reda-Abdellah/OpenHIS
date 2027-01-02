"""
Laboratory results of OpenELIS → ORU^R01 to the software of the site (DEF-059).

Off unless ORU_MLLP_HOST is set. The `messages` table is the queue. A result is
written there as `pending`, read from the integration-hub, then sent until the
receiver answers. It ends as `sent`, or as `error` when the receiver refuses it or
when the hub cannot give it as it is: an administrator can then send it again.
"""
import asyncio
import logging
import os
import time
from datetime import datetime, timezone

import httpx

from builder import build_lab_result
from database import get_db
from mllp_client import send_mllp
from parser import parse

log = logging.getLogger("hl7.results_out")

ORU_MLLP_HOST = os.environ.get("ORU_MLLP_HOST", "")
ORU_MLLP_PORT = int(os.environ.get("ORU_MLLP_PORT") or 2575)
INTEGRATION_HUB_URL = os.environ.get("INTEGRATION_HUB_URL", "http://integration-hub:8012")
SEND_INTERVAL_S = 15
# A receiver may be off for days: say so once an hour, not at each try.
SAY_AGAIN_S = 3600
_said_at: float | None = None


def _update(mid: int, **values) -> None:
    with get_db() as db:
        db.execute(f"UPDATE messages SET {', '.join(f'{k}=?' for k in values)} WHERE id=?",
                   (*values.values(), mid))


def enqueue(report_id: str) -> None:
    """Queue a report that OpenELIS validated or corrected. Its content is read
    when it is sent; one that is already waiting for that is enough."""
    with get_db() as db:
        waiting = db.execute("UPDATE messages SET status='pending' WHERE ref_id=? AND raw=''",
                             (report_id,))
        if not waiting.rowcount:
            db.execute("INSERT INTO messages (direction,msg_type,sending_app,raw,status,ref_id) "
                       "VALUES ('outbound','ORU^R01','OPENHIS','','pending',?)", (report_id,))


def requeue(mid: int) -> bool:
    """Queue again a result that ended in error. It is read again: an old value must
    not replace, at the receiver, a correction sent since."""
    with get_db() as db:
        return bool(db.execute(
            "UPDATE messages SET status='pending', raw='', error_msg=NULL, "
            "ref_id=substr(ref_id, 1, instr(ref_id || '@', '@') - 1) "
            "WHERE id=? AND direction='outbound' AND status='error' AND ref_id IS NOT NULL",
            (mid,)).rowcount)


async def _build(mid: int, report_id: str) -> str | None:
    """Write the message of a queued report. None if there is nothing to send now."""
    from sa_token import get_service_token
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{INTEGRATION_HUB_URL}/api/context/lab-results/{report_id}",
                        headers={"Authorization": f"Bearer {await get_service_token()}"})
    if r.status_code in (404, 422):
        _update(mid, status="error", error_msg=r.json()["detail"])
        return None
    if r.status_code != 409:
        r.raise_for_status()
        result = r.json()
        ref = f"{report_id}@{result['version']}"
    with get_db() as db:
        # 409: the laboratory is correcting it, and its validation is another event.
        # The same event can also come twice.
        if r.status_code == 409 or db.execute(
                "SELECT 1 FROM messages WHERE ref_id=?", (ref,)).fetchone():
            db.execute("DELETE FROM messages WHERE id=?", (mid,))
            return None
        corrected = db.execute("SELECT 1 FROM messages WHERE ref_id LIKE ? AND status<>'error'",
                               (f"{report_id}@%",)).fetchone() is not None
    raw = build_lab_result(result, corrected)
    patient = result["patient"]
    _update(mid, raw=raw, ref_id=ref, control_id=parse(raw)["control_id"], error_msg=None,
            patient_id=patient["mrn"],
            patient_name=f"{patient['firstname']} {patient['lastname']}".strip())
    return raw


async def _send(mid: int, raw: str) -> None:
    global _said_at
    ack = parse(await send_mllp(ORU_MLLP_HOST, ORU_MLLP_PORT, raw))
    if not ack["ack_code"]:
        raise ConnectionError("the receiver closed the connection without an answer")
    if _said_at is not None:
        _said_at = None
        log.info("%s:%s answers again", ORU_MLLP_HOST, ORU_MLLP_PORT)
    accepted = ack["ack_code"] in ("AA", "CA")
    _update(mid, status="sent" if accepted else "error", ack_status=ack["ack_code"],
            ack_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            error_msg=None if accepted else
            f"Refused by the receiver ({ack['ack_code']}): {ack['ack_text']}")


def _say_it_is_silent(exc: Exception) -> None:
    global _said_at
    if _said_at is None or time.monotonic() - _said_at >= SAY_AGAIN_S:
        _said_at = time.monotonic()
        log.warning("Results wait: %s:%s does not answer: %r", ORU_MLLP_HOST, ORU_MLLP_PORT, exc)


async def send_pending() -> None:
    """Send what waits, oldest first: a correction must not arrive before the result."""
    with get_db() as db:
        waiting = db.execute("SELECT id, raw, ref_id FROM messages WHERE direction='outbound' "
                             "AND status='pending' ORDER BY id").fetchall()
    for row in waiting:
        try:
            raw = row["raw"] or await _build(row["id"], row["ref_id"])
        except Exception as exc:        # not a reason to hold the others back
            log.warning("Result %s not read yet: %s", row["ref_id"], exc)
            _update(row["id"], error_msg=f"Not read from the integration-hub yet: {exc!r}"[:300])
            continue
        if not raw:
            continue
        try:
            await _send(row["id"], raw)
        except (OSError, LookupError, ValueError) as exc:
            _say_it_is_silent(exc)
            _update(row["id"], error_msg=f"Not sent yet: {exc!r}"[:300])
            return


async def send_loop() -> None:
    while True:
        try:
            await send_pending()
        except Exception:
            log.exception("Sending of laboratory results failed")
        await asyncio.sleep(SEND_INTERVAL_S)
