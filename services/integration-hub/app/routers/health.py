import asyncio
import time
import httpx
from fastapi import APIRouter
from app.config import is_deployed
from app.services import openmrs, openelis, odoo
from app import registry

router = APIRouter()


@router.get("/api/health")
async def health():
    probes = {name: probe for name, profile, probe in (
        ("openmrs",  "emr",        openmrs.health_check),
        ("openelis", "laboratory", openelis.health_check),
        ("odoo",     "erp",        odoo.async_health_check),
    ) if is_deployed(profile)}
    up = await asyncio.gather(*(probe() for probe in probes.values()))
    upstreams = {name: "up" if ok else "down" for name, ok in zip(probes, up)}
    # An Odoo outage is shown but does not make the hub degraded.
    clinical = [state for name, state in upstreams.items() if name != "odoo"]
    overall = "degraded" if "down" in clinical else "ok"
    return {"status": overall, "service": "integration-hub", "upstreams": upstreams}


@router.get("/api/registry")
def get_registry():
    """Return all registered service manifests."""
    return {"services": registry.all_services()}


@router.get("/api/platform/status")
async def platform_status():
    """
    Fan-out health check to every registered service.
    Each service is probed at http://{name}:{port}{health_path}.
    Returns an aggregated status plus per-service detail.
    """
    services = registry.all_services()

    async def _probe(svc: dict) -> dict:
        name        = svc.get("name", "unknown")
        port        = svc.get("port", 80)
        health_path = svc.get("health_path", "/api/health")
        url         = f"http://{name}:{port}{health_path}"
        t0          = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(url)
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            return {
                "name":        name,
                "status":      "up" if r.status_code == 200 else "degraded",
                "http_status": r.status_code,
                "latency_ms":  elapsed_ms,
                "display_name": svc.get("display_name", name),
                "profile":      svc.get("profile", ""),
            }
        except Exception as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000)
            return {
                "name":        name,
                "status":      "down",
                "error":       str(exc),
                "latency_ms":  elapsed_ms,
                "display_name": svc.get("display_name", name),
                "profile":      svc.get("profile", ""),
            }

    results = await asyncio.gather(*[_probe(s) for s in services])
    overall = "ok" if all(r["status"] == "up" for r in results) else "degraded"
    return {"status": overall, "services": results}
