"""
Watches the services of the site (DEF-132), and its disk. When one is down for five minutes, and when it is back:
a row in the audit log, and a message to OPENHIS_ALERT_WEBHOOK if the site has one.
"""
import asyncio
import logging
import os
import sys

import httpx

from database import audit, get_db
from routers.registry import update_status
from routers.services import check_all

log = logging.getLogger("admin.alerts")

_EVERY_S = 60
_AFTER = 5      # checks failed in a row: a restart or an upgrade is shorter


def webhook() -> str:
    url = os.environ.get("OPENHIS_ALERT_WEBHOOK", "").strip()
    if url and not url.startswith(("https://", "http://")):
        sys.exit("FATAL: OPENHIS_ALERT_WEBHOOK must start with https:// or http://")
    return url


async def watch() -> None:
    failed: dict[str, int] = {}
    unsent: list[str] = []
    while True:
        await asyncio.sleep(_EVERY_S)
        try:
            await look(failed, unsent)
        except Exception:
            log.exception("The services were not checked, next try in a minute")


async def look(failed: dict[str, int], unsent: list[str]) -> None:
    for service in await check_all():
        name, up = service["name"], service["status"] == "online"
        update_status(name, service["status"])
        failed[name] = 0 if up else failed.get(name, 0) + 1
        if up and _is_down(name):
            audit("system", "service-up", name)
            unsent.append("The disk of the server has room again" if name == "disk" else f"{name} is back")
        elif failed[name] >= _AFTER and not _is_down(name):
            why = f"HTTP {service['http_status']}" if "http_status" in service else "no answer"
            what = f"{name} has been down for {_AFTER} minutes ({why})"
            if name == "disk" and service["status"] == "degraded":
                why = service["data"]["free"]
                what = f"The disk of the server is almost full: {why}. The databases stop when it is"
            audit("system", "service-down", name, service.get("error", why))
            unsent.append(what)
    if unsent and await _send("\n".join(unsent)):
        unsent.clear()


def _is_down(name: str) -> bool:
    """What the audit log says: the admin service may have restarted since."""
    with get_db() as db:
        last = db.execute("SELECT action FROM audit_log WHERE target=? AND action IN ('service-down','service-up')"
                          " ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    return last is not None and last["action"] == "service-down"


async def _send(what: str) -> bool:
    url = webhook()
    if not url:
        return True
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            answer = await client.post(url, json={
                "text": f"OpenHIS, {os.environ.get('OPENHIS_PUBLIC_URL', '')}\n{what}"})
        if answer.is_success:
            return True
        why = f"HTTP {answer.status_code}"
    except httpx.HTTPError as exc:
        why = type(exc).__name__
    # Never the address: who has it can write in the channel.
    log.warning("OPENHIS_ALERT_WEBHOOK did not take the message, next try in a minute: %s", why)
    return False
