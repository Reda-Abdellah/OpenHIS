"""
One path for every cross-system write: try, audit the real outcome, queue what
failed.

A Route says how to deliver one kind of item. deliver() runs it, writes the
audit row that matches what happened and, on failure, leaves the item in the
durable retry queue. drain() replays the queue with exponential back-off
(BASE_BACKOFF_S × 2^(n-1), one hour at most), for about a week: an application
may stay down for a night. The first AUDITED_RETRIES failures have a row in the
audit log, the last of them as `retry_continues`; the next ones are in the log
of the service only. An item that is still refused after MAX_RETRY_ATTEMPTS is
audited as `retry_exhausted` and stays in the queue, idle, until an admin
triggers a sync.

Webhook events go through accept() before they are acknowledged: nobody would
send them again if the hub stopped before handling them.

Delivery is at-least-once. If a target commits a write but its answer is lost
(timeout, power cut), the retry sends it again: each send() must find what is
already there (app.filing for OpenMRS).
"""
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import httpx

import app.state as state
from app.db import audit, retry_queue

log = logging.getLogger("hub.delivery")

BASE_BACKOFF_S     = 15
MAX_BACKOFF_S      = 3600
AUDITED_RETRIES    = 5                  # about 8 minutes
MAX_RETRY_ATTEMPTS = 8 + 7 * 24         # one hour to reach MAX_BACKOFF_S, then a week
# Head start of the task that handles an accepted event over drain(). Longer
# than a first attempt can take, so that drain() only sees it after a crash.
ACCEPT_LEASE_S     = 120
# Then the new patients, orders and results come first.
DRAIN_S            = 20


class NotSupported(Exception):
    """The target has no place for this kind of item: audited, never retried."""


async def _nothing(resource_id: str, payload: dict, result: Any) -> None:
    return None


@dataclass(frozen=True)
class Route:
    resource_type: str
    direction: str
    ok_event: str | None      # None: a first-try success is not worth a row
    failed_event: str
    # Does the write. Raises, or returns None/False, when it did not happen.
    send: Callable[[dict], Awaitable[Any]]
    # Runs once the write is done; must not raise, or it would be sent again.
    on_delivered: Callable[[str, dict, Any], Awaitable[None]] = _nothing


ROUTES: dict[str, Route] = {}


def describe(exc: Exception) -> str:
    """Failure reason for the audit log, without the URL query string: patient
    lookups carry the MRN there."""
    if isinstance(exc, httpx.HTTPStatusError):
        req = exc.request
        return f"HTTP {exc.response.status_code} from {req.method} {req.url.host}{req.url.path}"
    return f"{type(exc).__name__}: {exc}"[:300]


async def accept(kind: str, resource_id: str, payload: dict) -> int:
    """Store an event so that it can be acknowledged; returns its queue entry."""
    return await retry_queue.put(kind, resource_id, payload, 0,
                                 time.time() + ACCEPT_LEASE_S)


async def deliver(kind: str, resource_id: str, payload: dict,
                  attempts: int = 0, entry: int | None = None) -> bool:
    """Try one delivery. `attempts` is the retry number, 0 for the first try;
    `entry` is the queue entry this delivery settles, if it has one."""
    route = ROUTES[kind]
    try:
        result = await route.send(payload)
        if result is None or result is False:
            raise RuntimeError("the adapter reported that nothing was written")
    except NotSupported as exc:
        if entry is not None:
            await retry_queue.remove(entry)
        await audit.log_event(route.failed_event, route.resource_type, resource_id,
                              route.direction, "not_supported", str(exc),
                              attempts=max(attempts, 1))
        return False
    except Exception as exc:
        await _record_failure(kind, resource_id, payload, attempts, describe(exc))
        return False

    await route.on_delivered(resource_id, payload, result)
    if entry is not None:
        await retry_queue.remove(entry)
    event = "retry_ok" if attempts else route.ok_event
    if event:
        await audit.log_event(event, route.resource_type, resource_id,
                              route.direction, "ok", attempts=max(attempts, 1))
    return True


async def _record_failure(kind: str, resource_id: str, payload: dict,
                          attempts: int, detail: str) -> None:
    route = ROUTES[kind]
    log.warning("%s %s/%s failed (retry %d/%d): %s", route.direction, route.resource_type,
                resource_id, attempts, MAX_RETRY_ATTEMPTS, detail)
    if attempts < MAX_RETRY_ATTEMPTS:
        await retry_queue.put(kind, resource_id, payload, attempts + 1,
                              time.time() + min(BASE_BACKOFF_S * 2 ** attempts, MAX_BACKOFF_S))
        if attempts > AUDITED_RETRIES:
            return
        if attempts == AUDITED_RETRIES:
            state.errors += 1
        event, status = ((route.failed_event, "failed") if not attempts
                         else ("retry_rescheduled", "retry_scheduled")
                         if attempts < AUDITED_RETRIES else ("retry_continues", "failed"))
    else:
        await retry_queue.put(kind, resource_id, payload, attempts, None)
        event, status = "retry_exhausted", "failed"
    await audit.log_event(event, route.resource_type, resource_id,
                          route.direction, status, detail, attempts=max(attempts, 1))


async def drain() -> int:
    """Try the queued items whose back-off has elapsed, for DRAIN_S. Returns how
    many are left for the next cycle."""
    entries, end = await retry_queue.due(time.time()), time.time() + DRAIN_S
    for n, entry in enumerate(entries):
        if time.time() > end:
            return len(entries) - n
        # Read now: the one before may have brought a newer payload for this one.
        if not (item := await retry_queue.get(entry)):
            continue
        if item[0] in ROUTES:
            await deliver(*item)
        else:           # the site went back to this version: kept for the next upgrade
            log.warning("%s %s: this version cannot send it", *item[:2])
            await retry_queue.put(*item[:4], time.time() + MAX_BACKOFF_S)
    return 0
