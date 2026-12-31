"""
How long a service keeps its audit log: AUDIT_RETENTION_DAYS.

Without a value, or with 0, nothing is ever deleted: the law of many countries
wants these logs kept for years, so the site has to choose.
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

log = logging.getLogger("openhis_sdk.retention")

_DAY_S = 86400
_MAX_DAYS = 36500


def audit_retention_days() -> int:
    """AUDIT_RETENTION_DAYS, 0 = for ever. Exits on anything else than a number of days."""
    value = os.environ.get("AUDIT_RETENTION_DAYS", "").strip() or "0"
    if not value.isdecimal() or int(value) > _MAX_DAYS:
        sys.exit(f"FATAL: AUDIT_RETENTION_DAYS must be a number of days up to {_MAX_DAYS}, "
                 f"or 0 to keep everything, not {value!r}")
    return int(value)


async def prune_audit_log(days: int, delete_before: Callable[[datetime], Awaitable[int]]) -> None:
    """
    At the start, then once a day, call delete_before(date) for the rows older than `days`.

    delete_before returns how many rows it deleted, and leaves a row about it in the log.
    """
    while days:
        try:
            deleted = await delete_before(datetime.now(timezone.utc) - timedelta(days=days))
            log.info("Audit log: %d row(s) older than %d days deleted", deleted, days)
        except Exception:
            log.exception("Audit log: the old rows could not be deleted, next try in a day")
        await asyncio.sleep(_DAY_S)
