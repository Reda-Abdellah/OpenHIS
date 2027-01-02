"""
Service health — delegates to the registry router for live checks.
Kept for backward-compatibility; the registry router is now the source of truth.
"""
import asyncio, datetime, os, shutil, time
import httpx
import redis.asyncio as redis
from fastapi import APIRouter, Depends
from jwt_auth import require_roles
from database import get_db, rows_to_list

router = APIRouter(prefix="/api/services", tags=["services"])


_DISK_LOW = 0.10    # part of the disk that is free: PostgreSQL and Redis stop on a full one


async def check(name: str, url: str, path: str | None) -> dict:
    t0 = time.monotonic()
    try:
        if url.startswith("disk:"):
            disk = shutil.disk_usage(url.removeprefix("disk:"))
            free = f"{disk.free / 1e9:.0f} GB free of {disk.total / 1e9:.0f}"
            return {"name": name, "url": url, "path": path, "data": {"free": free},
                    "status": "online" if disk.free >= disk.total * _DISK_LOW else "degraded"}
        if url.startswith("redis://"):      # the password is in REDIS_URL, not in the registry
            async with redis.from_url(os.environ.get("REDIS_URL", ""), socket_timeout=3,
                                      socket_connect_timeout=3) as bus:
                await bus.ping()
            return {"name": name, "url": url, "path": path, "status": "online",
                    "response_ms": round((time.monotonic() - t0) * 1000), "data": {}}
        async with httpx.AsyncClient(timeout=3.0) as c:
            r   = await c.get(url)
            ms  = round((time.monotonic() - t0) * 1000)
            data = {}
            try:
                data = r.json()
            except Exception:
                pass
            # Not a redirect: an OpenELIS that is dead answers each request with one.
            status = "online" if r.is_success else "degraded"
            return {"name": name, "url": url, "path": path,
                    "status": status, "http_status": r.status_code,
                    "response_ms": ms, "data": data}
    except Exception as e:
        ms = round((time.monotonic() - t0) * 1000)
        return {"name": name, "url": url, "path": path,
                "status": "offline", "response_ms": ms,
                "error": str(e)[:80] or type(e).__name__}


async def check_all() -> list[dict]:
    with get_db() as db:
        rows = rows_to_list(
            db.execute(
                "SELECT name, health_url, nginx_path FROM service_registry ORDER BY profile, name"
            ).fetchall()
        )

    return await asyncio.gather(*[check(r["name"], r["health_url"], r["nginx_path"]) for r in rows])


@router.get("")
async def get_services(_: dict = Depends(require_roles("admin"))):
    """
    Health check all registered services.
    Pulls the service list from the registry so it automatically reflects
    which services OPM has enabled.
    """
    results = await check_all()
    online  = sum(1 for r in results if r["status"] == "online")
    offline = sum(1 for r in results if r["status"] == "offline")
    degraded= sum(1 for r in results if r["status"] == "degraded")
    return {
        "services":   results,
        "online":     online,
        "offline":    offline,
        "degraded":   degraded,
        "total":      len(results),
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
