"""
The integration-hub, as the AI controller uses it (DEF-041).

It is told of each completed job, then reads it (GET /api/jobs/{id}) and decides what
becomes of the result. A job is owed to it (jobs.hub_notified = 0) until it accepts the
notice. It also gives the laboratory result that a pipeline analyses.
"""
import asyncio
import logging
import os

import httpx

from database import get_db

log = logging.getLogger("ai-controller.hub")

HUB_URL = os.environ.get("FHIR_BRIDGE_URL", "")
RETRY_INTERVAL_S = 60
_lock = asyncio.Lock()


async def _call(method: str, path: str, **kwargs) -> httpx.Response:
    from sa_token import get_service_token
    async with httpx.AsyncClient(timeout=30) as c:
        return await c.request(method, f"{HUB_URL}{path}", **kwargs, headers={
            "Authorization": f"Bearer {await get_service_token()}"})


async def notify_pending() -> None:
    """Tell the hub of the completed jobs that it does not know yet. Never raises."""
    if not HUB_URL:
        return
    async with _lock:       # the loop and a job must not send the same notice
        with get_db() as db:
            owed = [r["id"] for r in db.execute(
                "SELECT id FROM jobs WHERE hub_notified=0 ORDER BY finished_at")]
        for job_id in owed:
            try:
                (await _call("POST", "/api/events/ai-job-completed",
                             json={"job_id": job_id})).raise_for_status()
            except Exception as exc:
                log.warning("The hub does not take the completed jobs, %d wait: %s: %s",
                            len(owed) - owed.index(job_id), type(exc).__name__, exc)
                return
            with get_db() as db:
                db.execute("UPDATE jobs SET hub_notified=1 WHERE id=?", (job_id,))


async def notify_loop() -> None:
    while True:
        await notify_pending()
        await asyncio.sleep(RETRY_INTERVAL_S)


async def get_lab_result(report_id: str) -> dict:
    """The patient and the values of one OpenELIS report. Raises when the hub cannot
    give them: a pipeline must not run without them."""
    r = await _call("GET", f"/api/context/lab-results/{report_id}")
    if r.status_code in (404, 409, 422):
        raise RuntimeError(f"no laboratory result to analyse: {r.json()['detail']}")
    r.raise_for_status()
    return r.json()
