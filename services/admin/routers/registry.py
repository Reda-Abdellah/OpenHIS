"""
Service Registry — live catalog of active OpenHIS services.

Populated via:
  - Startup: the services that are always on, and those of the active profiles
    (x-openhis.health of each compose file)
  - POST/DELETE calls of an administrator, for other services

GET  /api/registry           — list all services with live health
GET  /api/registry/{name}    — single service + live health
POST /api/registry           — register / upsert (OPM or admin auth)
DELETE /api/registry/{name}  — deregister (OPM or admin auth)
"""
import asyncio, datetime, json
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from jwt_auth import require_roles
from database import get_db, rows_to_list, row_to_dict, audit
from routers.platform import PROFILE_NAMES, active_profiles, load_profile_meta
from routers.services import check

router = APIRouter(prefix="/api/registry", tags=["registry"])


class ServiceEntry(BaseModel):
    name:         str
    profile:      str = "base"
    internal_url: str
    health_url:   str
    nginx_path:   str | None = None
    metadata:     dict = {}


# ── Base services seeded on startup ───────────────────────────────────────────
BASE_SERVICES = [
    ServiceEntry(
        name="admin", profile="base",
        internal_url="http://admin:8011",
        health_url="http://admin:8011/api/health",
        nginx_path="/admin",
    ),
    ServiceEntry(
        name="mpi", profile="base",
        internal_url="http://mpi:8007",
        health_url="http://mpi:8007/api/health",
        nginx_path="/mpi",
    ),
    ServiceEntry(
        name="integration-hub", profile="base",
        internal_url="http://integration-hub:8012",
        health_url="http://integration-hub:8012/api/health",
        nginx_path="/integration-hub",
    ),
    ServiceEntry(
        name="hl7", profile="base",
        internal_url="http://hl7:8009",
        health_url="http://hl7:8009/api/health",
        nginx_path="/hl7",
    ),
    ServiceEntry(
        name="keycloak", profile="base",
        internal_url="http://keycloak:8080",
        health_url="http://keycloak:8080/keycloak/realms/openhis",
        nginx_path="/keycloak/",
    ),
    ServiceEntry(
        name="nginx", profile="base",
        internal_url="http://nginx",
        health_url="http://nginx/health",
        nginx_path="/",
    ),
    ServiceEntry(       # nothing goes from one application to another without it
        name="redis", profile="base",
        internal_url="redis://redis:6379",
        health_url="redis://redis:6379",
    ),
    ServiceEntry(       # the volume of this service: on the same disk as those of the databases
        name="disk", profile="base",
        internal_url="disk:/data",
        health_url="disk:/data",
    ),
]


def _services_of(profile: str) -> list[ServiceEntry]:
    return [ServiceEntry(name=s["name"], profile=profile, health_url=s["url"], nginx_path=s.get("page"),
                         internal_url="/".join(s["url"].split("/")[:3]))
            for s in load_profile_meta(profile).get("health", [])]


def seed_services():
    """Called at startup: the services that are always on, and those of the active profiles."""
    active = active_profiles()
    with get_db() as db:
        for s in [*BASE_SERVICES, *(s for p in active for s in _services_of(p))]:
            db.execute(
                """INSERT INTO service_registry
                   (name, profile, internal_url, health_url, nginx_path, metadata)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET profile=excluded.profile, nginx_path=excluded.nginx_path,
                       internal_url=excluded.internal_url, health_url=excluded.health_url""",
                (s.name, s.profile, s.internal_url, s.health_url,
                 s.nginx_path, json.dumps(s.metadata)),
            )
        for s in (s for p in PROFILE_NAMES if p not in active for s in _services_of(p)):
            db.execute("DELETE FROM service_registry WHERE name=?", (s.name,))


# ── Health probe ───────────────────────────────────────────────────────────────

async def _probe(entry: dict) -> dict:
    found = await check(entry["name"], entry["health_url"], entry["nginx_path"])
    return {**entry, **{k: found[k] for k in ("status", "response_ms", "error") if k in found}}


def update_status(name: str, status: str):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with get_db() as db:
        db.execute(
            "UPDATE service_registry SET status=?, last_seen=COALESCE(?, last_seen) WHERE name=?",
            (status, now if status == "online" else None, name),
        )


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("")
async def list_services(_: dict = Depends(require_roles("admin"))):
    with get_db() as db:
        rows = rows_to_list(
            db.execute("SELECT * FROM service_registry ORDER BY profile, name").fetchall()
        )
    results = await asyncio.gather(*[_probe(r) for r in rows])
    for r in results:
        update_status(r["name"], r["status"])
    online  = sum(1 for r in results if r["status"] == "online")
    offline = sum(1 for r in results if r["status"] == "offline")
    return {
        "services": results,
        "online": online, "offline": offline,
        "degraded": len(results) - online - offline,
        "total": len(results),
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }


@router.get("/{name}")
async def get_service(name: str, _: dict = Depends(require_roles("admin"))):
    with get_db() as db:
        row = row_to_dict(
            db.execute("SELECT * FROM service_registry WHERE name=?", (name,)).fetchone()
        )
    if not row:
        raise HTTPException(404, f"Service '{name}' not in registry")
    result = await _probe(row)
    update_status(name, result["status"])
    return result


@router.post("", status_code=201)
async def register_service(entry: ServiceEntry, claims: dict = Depends(require_roles("admin"))):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with get_db() as db:
        db.execute(
            """INSERT INTO service_registry
               (name, profile, internal_url, health_url, nginx_path, metadata, registered_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET
                 profile=excluded.profile,
                 internal_url=excluded.internal_url,
                 health_url=excluded.health_url,
                 nginx_path=excluded.nginx_path,
                 metadata=excluded.metadata,
                 registered_at=excluded.registered_at""",
            (entry.name, entry.profile, entry.internal_url, entry.health_url,
             entry.nginx_path, json.dumps(entry.metadata), now),
        )
    audit(claims.get("preferred_username", "unknown"), "service-registered",
          target=entry.name,
          detail=f"profile={entry.profile} url={entry.internal_url}")
    return {"registered": entry.name}


@router.delete("/{name}", status_code=200)
async def deregister_service(name: str, claims: dict = Depends(require_roles("admin"))):
    with get_db() as db:
        db.execute("DELETE FROM service_registry WHERE name=?", (name,))
    audit(claims.get("preferred_username", "unknown"), "service-deregistered",
          target=name)
    return {"deregistered": name}
