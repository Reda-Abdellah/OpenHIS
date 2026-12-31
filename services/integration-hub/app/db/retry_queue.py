"""
Durable queue of the deliveries still owed: webhook events being handled and
anything that failed.

Kept in SQLite next to the audit log, so a restart (the first thing done
during an outage) does not lose them. A row leaves the table only once the
target system has accepted the item. When the attempts are exhausted the row
stays, with no next_retry_at, until requeue_failed() gives it a new round.

There is one row per item; storing it again replaces the row and its entry id.
remove() takes that id, so finishing an old delivery cannot erase a newer
event about the same item.

The payload is what is needed to try again; for polled items that is the FHIR
resource itself, so this file holds PHI like the other service databases.
"""
import json
from contextlib import asynccontextmanager
from typing import AsyncIterator

import aiosqlite

from app.config import AUDIT_DB_PATH
from app.db import write_lock

_SCHEMA = """
CREATE TABLE IF NOT EXISTS retry_queue (
    entry         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT    NOT NULL,
    resource_id   TEXT    NOT NULL,
    payload       TEXT    NOT NULL,
    attempts      INTEGER NOT NULL,
    next_retry_at REAL,
    UNIQUE (kind, resource_id)
)
"""
# Messages already taken in: put_message() must recognise a repeat even once
# everything it brought has been delivered.
_MESSAGES = "CREATE TABLE IF NOT EXISTS received_messages (message TEXT PRIMARY KEY)"


@asynccontextmanager
async def _connect() -> AsyncIterator[aiosqlite.Connection]:
    async with write_lock, aiosqlite.connect(AUDIT_DB_PATH) as db:
        await db.execute(_SCHEMA)
        await db.execute(_MESSAGES)
        yield db
        await db.commit()


async def put(kind: str, resource_id: str, payload: dict,
              attempts: int, next_retry_at: float | None) -> int:
    """Store a delivery and return its entry id. next_retry_at=None means the
    attempts are exhausted."""
    async with _connect() as db:
        cur = await db.execute(
            "INSERT OR REPLACE INTO retry_queue"
            " (kind, resource_id, payload, attempts, next_retry_at) VALUES (?,?,?,?,?)",
            (kind, resource_id, json.dumps(payload), attempts, next_retry_at),
        )
        return cur.lastrowid


async def put_message(message: str, kind: str, items: dict[str, dict],
                      next_retry_at: float) -> bool:
    """Store the deliveries a message asks for ({resource_id: payload}), all or
    none. False if this message was already stored: nothing is added."""
    async with _connect() as db:
        cur = await db.execute("INSERT OR IGNORE INTO received_messages VALUES (?)", (message,))
        if not cur.rowcount:
            return False
        await db.executemany(
            "INSERT INTO retry_queue"
            " (kind, resource_id, payload, attempts, next_retry_at) VALUES (?,?,?,0,?)",
            [(kind, rid, json.dumps(payload), next_retry_at) for rid, payload in items.items()],
        )
    return True


async def refresh(kind: str, resource_id: str, payload: dict) -> bool:
    """True if the item is already in the queue, now with this newer payload. One that
    was given up gets a new round of attempts if the payload has changed: someone may
    have corrected what was wrong."""
    new = json.dumps(payload)
    async with _connect() as db:
        await db.execute(
            "UPDATE retry_queue SET attempts=1, next_retry_at=0 WHERE kind=? AND resource_id=?"
            " AND next_retry_at IS NULL AND payload<>?", (kind, resource_id, new))
        cur = await db.execute(
            "UPDATE retry_queue SET payload=? WHERE kind=? AND resource_id=?",
            (new, kind, resource_id),
        )
        return cur.rowcount > 0


async def remove(entry: int) -> None:
    async with _connect() as db:
        await db.execute("DELETE FROM retry_queue WHERE entry=?", (entry,))


async def due(now: float) -> list[int]:
    """Entry ids of the items to try now."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT entry FROM retry_queue WHERE next_retry_at <= ? ORDER BY next_retry_at",
            (now,),
        )
        return [entry for entry, in await cur.fetchall()]


async def get(entry: int) -> tuple[str, str, dict, int, int] | None:
    """(kind, resource_id, payload, attempts, entry), None if it is done meanwhile."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT kind, resource_id, payload, attempts, entry FROM retry_queue"
            " WHERE entry=?", (entry,))
        row = await cur.fetchone()
    return (*row[:2], json.loads(row[2]), *row[3:]) if row else None


async def depth() -> int:
    """Number of deliveries still to be made (exhausted ones excluded)."""
    async with _connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM retry_queue WHERE next_retry_at IS NOT NULL")
        return (await cur.fetchone())[0]


async def requeue_failed(retries: int) -> None:
    """Give a new round of attempts, now, to the items that have failed at least
    this number of retries."""
    async with _connect() as db:
        await db.execute(
            "UPDATE retry_queue SET attempts=1, next_retry_at=0"
            " WHERE next_retry_at IS NULL OR attempts > ?", (retries,))
