"""DEF-049: what the collector stores, from the HTTP calls to the dashboard API.

A source that could not be read gives null metrics and a warning. It must never
give 0, which means that the source answered and has none.
"""
import asyncio
import os
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

HUB = "http://localhost:19999/api/context/counts"
RIS = "http://localhost:19999/api/orders/counts"
AI  = "http://localhost:19999/api/jobs/stats"

COUNTS = {"patients": 120, "patients_updated_today": 3, "active_visits": 7,
          "lab_tests_pending": 5, "lab_tests_completed": 41}
ORDERS = {"by_status": {"PENDING": 1, "IN_PROGRESS": 1, "COMPLETED": 3, "CANCELLED": 1}}
JOBS = {"total": 5, "avg_duration_ms": 2000,
        "by_status": {"COMPLETED": 2, "FAILED": 1, "RUNNING": 1, "PENDING": 1}}

FAILURES = {
    "401":          {"return_value": httpx.Response(401)},
    "500":          {"return_value": httpx.Response(500)},
    "sso-redirect": {"return_value": httpx.Response(302, headers={"Location": "/login"})},
    "html":         {"return_value": httpx.Response(200, text="<html>login</html>")},
    "timeout":      {"side_effect": httpx.ReadTimeout("slow")},
    "unreachable":  {"side_effect": httpx.ConnectError("down")},
}


@pytest.fixture
def sources(client):
    """Every source answers. `client` comes first: its first collection must
    not be mocked."""
    with respx.mock(assert_all_called=False) as router:
        router.post(os.environ["KEYCLOAK_TOKEN_URL"], name="keycloak").mock(
            return_value=httpx.Response(200, json={"access_token": "analytics-token", "expires_in": 300}))
        router.get(HUB, name="hub").mock(return_value=httpx.Response(200, json=COUNTS))
        router.get(RIS, name="ris").mock(return_value=httpx.Response(200, json=ORDERS))
        router.get(AI, name="ai").mock(return_value=httpx.Response(200, json=JOBS))
        yield router


@pytest.fixture
def collect(client):
    def run() -> dict:
        import collector
        asyncio.run(collector.collect_and_store())
        summary = client.get("/api/metrics/summary").json()
        return {d: summary[d]["data"] for d in ("ehr", "orders", "lis", "ai")}
    return run


def test_every_metric_when_every_source_answers(sources, collect):
    assert collect() == {
        "ehr": {"total_patients": 120, "patients_updated_today": 3, "active_visits": 7},
        "orders": {"lab_pending": 5, "lab_completed": 41,
                   "imaging_pending": 2, "imaging_completed": 3},
        "lis": {"pending_reports": 5, "final_reports": 41},
        "ai": {"total": 5, "failed": 1, "running": 1, "success_rate": 66.7,
               "avg_duration_ms": 2000,
               "by_status": {"COMPLETED": 2, "FAILED": 1, "RUNNING": 1, "PENDING": 1}},
    }


def test_every_call_carries_the_service_token(sources, collect):
    collect()
    for name in ("hub", "ris", "ai"):
        call = sources[name].calls.last
        assert call.request.headers["Authorization"] == "Bearer analytics-token", name


HUB_METRICS = {"ehr": {"total_patients", "patients_updated_today", "active_visits"},
               "orders": {"lab_pending", "lab_completed"},
               "lis": {"pending_reports", "final_reports"}}
SOURCES = {
    "hub": HUB_METRICS,
    "ris": {"orders": {"imaging_pending", "imaging_completed"}},
    "ai":  {"ai": {"total", "failed", "running", "success_rate", "avg_duration_ms", "by_status"}},
}


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES)
@pytest.mark.parametrize("source", SOURCES)
def test_an_unreadable_source_is_null_everywhere_it_counts(
        sources, collect, caplog, source, failure):
    expected = collect()
    for domain, metrics in SOURCES[source].items():
        expected[domain].update(dict.fromkeys(metrics))
    caplog.clear()
    sources[source].mock(**{"return_value": None, "side_effect": None, **failure})
    assert collect() == expected
    warnings = [r.getMessage() for r in caplog.records
                if r.name == "analytics.collector" and r.levelname == "WARNING"]
    assert len(warnings) == 1 and str(sources[source].calls.last.request.url) in warnings[0]


def test_an_outage_replaces_the_last_numbers_and_adds_no_trend_point(client, sources, collect):
    """Without a new snapshot the dashboard would go on showing the old one."""
    collect()
    sources["keycloak"].mock(return_value=httpx.Response(503))
    import sa_token
    sa_token._cache["expires_at"] = 0
    after = collect()
    assert {v for domain in after.values() for v in domain.values()} == {None}
    for domain, metric, points in [("ehr", "total_patients", [120.0]),
                                   ("orders", "imaging_pending", [2.0]),
                                   ("ai", "success_rate", [66.7])]:
        series = client.get(f"/api/metrics/trends?domain={domain}&metric={metric}").json()["series"]
        assert [p["value"] for p in series] == points, metric


def test_one_count_the_hub_could_not_read(sources, collect):
    sources["hub"].mock(return_value=httpx.Response(200, json={**COUNTS, "active_visits": None}))
    assert collect()["ehr"] == {
        "total_patients": 120, "patients_updated_today": 3, "active_visits": None}


def test_a_real_zero_stays_zero(sources, collect):
    sources["hub"].mock(return_value=httpx.Response(200, json=dict.fromkeys(COUNTS, 0)))
    sources["ris"].mock(return_value=httpx.Response(200, json={"by_status": {}}))
    sources["ai"].mock(return_value=httpx.Response(
        200, json={"total": 0, "by_status": {}, "avg_duration_ms": None}))
    stored = collect()
    assert stored["ehr"] == {"total_patients": 0, "patients_updated_today": 0, "active_visits": 0}
    assert (stored["orders"]["imaging_pending"], stored["orders"]["imaging_completed"]) == (0, 0)
    # No finished job: there is no success rate yet, and certainly not 0 %.
    assert stored["ai"] == {"total": 0, "by_status": {}, "failed": 0, "running": 0}


@pytest.mark.parametrize("profiles", [{"emr", "analytics"}, set()])
def test_modules_that_are_not_deployed_have_no_metric_and_no_warning(
        sources, collect, monkeypatch, caplog, profiles):
    import collector
    monkeypatch.setattr(collector, "_PROFILES", profiles)
    emr_only = {k: v for k, v in COUNTS.items() if not k.startswith("lab_")}
    sources["hub"].mock(return_value=httpx.Response(200, json=emr_only))
    stored = collect()
    assert (stored["orders"], stored["lis"], stored["ai"]) == ({}, {}, {})
    assert not sources["ris"].called and not sources["ai"].called
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_csv_export_survives_metrics_that_come_and_go(client, sources, collect, seed):
    """Rows written by earlier versions, or before a module was enabled, have
    other columns than the newest one."""
    ts = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
    seed("ehr", {"total_patients": 9, "active_encounters": 0}, ts=ts)
    collect()
    r = client.get("/api/export/ehr")
    assert r.status_code == 200
    header, newest, oldest = r.text.splitlines()
    assert header == "captured_at,total_patients,patients_updated_today,active_visits,active_encounters"
    assert newest.endswith(",120,3,7,")
    assert oldest == f"{ts},9,,,0"


# ── the dashboard page ────────────────────────────────────────────────────────

def test_page_reads_the_metrics_the_collector_writes(client, sources, collect):
    page = client.get("/").text
    stored = collect()
    # Shown as "—": turnaround times are not computed by anything yet.
    stored["orders"].update(lab_tat_hours=None, imaging_tat_hours=None)
    for variable, domain in (("ehr", "ehr"), ("ord", "orders"), ("ai", "ai")):
        assert set(re.findall(rf"\b{variable}\.(\w+)", page)) <= set(stored[domain]), domain
    trends = re.findall(r"trends\?domain=(\w+)&metric=(\w+)", page)
    assert len(trends) == 4
    for domain, metric in trends:
        assert metric in stored[domain]


def test_page_never_replaces_a_missing_number_by_zero(client):
    assert re.findall(r".*(?:\|\||\?\?)\s*0\b.*", client.get("/").text) == []


def test_page_sends_the_portal_token(client):
    """The API answers 401 without it, even to somebody signed in. A plain link
    cannot send it: the CSV files go through the same function as the rest."""
    page = client.get("/").text
    assert "openhis_token=" in page
    assert page.count("fetch(") == 1 and "headers:authHeader()" in page
    assert 'href="api/' not in page
