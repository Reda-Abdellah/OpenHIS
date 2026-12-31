"""
Pulls metrics from the integration hub (OpenMRS and OpenELIS counts), RIS and
AI Controller, then stores JSON snapshots in SQLite.

Domain keys (preserved for frontend compat):
  ehr     → patient / visit counts from OpenMRS
  orders  → lab test counts from OpenELIS, imaging order counts from RIS
  lis     → lab test counts from OpenELIS
  ai      → AI pipeline job metrics

A metric is null when its source could not be read, and missing when it has no
value (module not deployed, no job finished yet). 0 always means that the source
answered 0.
"""
import datetime
import json
import logging
import os

import httpx

from database import get_db

log = logging.getLogger("analytics.collector")

HUB_URL = os.environ.get("INTEGRATION_HUB_URL", "http://integration-hub:8012")
RIS_URL = os.environ.get("RIS_URL",             "http://ris:8002/api")
AI_URL  = os.environ.get("AI_CONTROLLER_URL",   "http://ai-controller:8000/api")

# Active profiles: none when it is empty. Not set: unknown, every module is then assumed deployed.
_NAMES = os.environ.get("OPENHIS_PROFILES")
_PROFILES = None if _NAMES is None else {p.strip() for p in _NAMES.split(",") if p.strip()}

_LAST_REFRESH: dict = {}


async def _get(client: httpx.AsyncClient, url: str):
    """JSON answer of a platform service, or None when it could not be read."""
    from sa_token import get_service_token
    try:
        token = await get_service_token()
        r = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        return r.json()
    except Exception as e:
        log.warning(f"Source unavailable, its metrics are stored as null: "
                    f"GET {url} → {type(e).__name__}: {e}")
        return None


def _hub_metrics(counts: dict | None, names: dict[str, str]) -> dict:
    """{metric: count} for names = {metric: name of the count in the hub}."""
    if counts is None:
        return dict.fromkeys(names)
    return {metric: counts[name] for metric, name in names.items() if name in counts}


def _imaging_metrics(counts: dict | None) -> dict:
    if counts is None:
        return {"imaging_pending": None, "imaging_completed": None}
    by_status = counts["by_status"]
    return {
        "imaging_pending":   sum(n for status, n in by_status.items()
                                 if status not in ("COMPLETED", "CANCELLED")),
        "imaging_completed": by_status.get("COMPLETED", 0),
    }


def _ai_metrics(stats: dict | None) -> dict:
    if stats is None:
        return dict.fromkeys(
            ("total", "by_status", "success_rate", "avg_duration_ms", "failed", "running"))
    by_status = stats["by_status"]
    completed, failed = by_status.get("COMPLETED", 0), by_status.get("FAILED", 0)
    metrics = {
        "total":     stats["total"],
        "by_status": by_status,
        "failed":    failed,
        "running":   by_status.get("RUNNING", 0),
    }
    if completed + failed:   # a job that waits or runs has not failed
        metrics["success_rate"] = round(completed / (completed + failed) * 100, 1)
    if stats["avg_duration_ms"] is not None:
        metrics["avg_duration_ms"] = stats["avg_duration_ms"]
    return metrics


async def collect_all() -> dict:
    # Longer than the hub waits for OpenMRS and OpenELIS (15 s, plus its token).
    async with httpx.AsyncClient(timeout=30.0) as c:
        counts = await _get(c, f"{HUB_URL}/api/context/counts")
        result = {
            "ehr": _hub_metrics(counts, {
                "total_patients":         "patients",
                "patients_updated_today": "patients_updated_today",
                "active_visits":          "active_visits",
            }),
            "orders": _hub_metrics(counts, {
                "lab_pending":   "lab_tests_pending",
                "lab_completed": "lab_tests_completed",
            }),
            "lis": _hub_metrics(counts, {
                "pending_reports": "lab_tests_pending",
                "final_reports":   "lab_tests_completed",
            }),
            "ai": {},
        }
        if _PROFILES is None or "imaging" in _PROFILES:
            result["orders"].update(_imaging_metrics(await _get(c, f"{RIS_URL}/orders/counts")))
            result["ai"] = _ai_metrics(await _get(c, f"{AI_URL}/jobs/stats"))
    return result


async def collect_and_store():
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        data = await collect_all()
        with get_db() as db:
            for domain, payload in data.items():
                if payload is not None:
                    db.execute(
                        "INSERT INTO snapshots(domain,data,captured_at) VALUES(?,?,?)",
                        (domain, json.dumps(payload), now)
                    )
                    _LAST_REFRESH[domain] = now
            db.execute("DELETE FROM snapshots WHERE captured_at < datetime('now', '-90 days')")
        log.info(f"Metrics stored: domains={list(data.keys())} at {now}")
    except Exception as e:
        log.error(f"collect_and_store failed: {e}")
