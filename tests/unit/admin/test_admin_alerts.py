"""DEF-132: the dashboard knew four services only, and nobody was told when one was down."""
import asyncio
import json
import logging
from pathlib import Path
from shutil import _ntuple_diskusage as disk_usage

import fakeredis
import httpx
import pytest
import respx
import yaml

PROFILES = Path(__file__).parents[3] / "compose" / "profiles"
WEBHOOK = "https://chat.hospital.test/hooks/SECRET"


def names(client, auth_headers):
    return {s["name"] for s in client.get("/api/services", headers=auth_headers).json()["services"]}


def seed(monkeypatch, profiles):
    monkeypatch.setenv("OPENHIS_PROFILES", profiles)
    from routers.registry import seed_services
    seed_services()


@pytest.mark.parametrize("profile", ["emr", "laboratory", "imaging", "erp", "analytics"])
def test_the_dashboard_has_every_service_of_an_active_profile(client, auth_headers, monkeypatch, profile):
    """All those that answer over HTTP: what is missing here could be down without anybody knowing.
    The simulator refuses to start on a site in service."""
    services = yaml.safe_load((PROFILES / f"{profile}.yml").read_text())["services"]
    expected = {name for name, s in services.items() if s.get("restart") == "unless-stopped"
                and not name.endswith("-db") and name not in ("docker-socket-proxy", "simulator")}
    base = names(client, auth_headers)
    assert base == {"admin", "mpi", "integration-hub", "hl7", "keycloak", "nginx", "redis", "disk"}
    seed(monkeypatch, profile)
    assert expected and names(client, auth_headers) - base == expected


def test_a_service_goes_with_its_profile(client, auth_headers, monkeypatch):
    seed(monkeypatch, "emr,erp")
    client.post("/api/registry", headers=auth_headers, json={
        "name": "ours", "profile": "erp", "internal_url": "http://ours", "health_url": "http://ours"})
    seed(monkeypatch, "emr")
    found = names(client, auth_headers)
    assert "openmrs" in found and "odoo" not in found and "ours" in found


def test_an_upgrade_changes_the_address_of_a_service(client, auth_headers, monkeypatch):
    client.post("/api/registry", headers=auth_headers, json={
        "name": "odoo", "profile": "erp", "internal_url": "http://old", "health_url": "http://old"})
    seed(monkeypatch, "erp")
    [odoo] = [s for s in client.get("/api/registry", headers=auth_headers).json()["services"] if s["name"] == "odoo"]
    assert "old" not in odoo["health_url"]


@pytest.fixture
def site(client, monkeypatch):
    """The services that are always on; `site.look(n)` checks them n times."""
    monkeypatch.setenv("OPENHIS_ALERT_WEBHOOK", WEBHOOK)
    monkeypatch.setenv("OPENHIS_PUBLIC_URL", "https://his.hospital.test")
    import alerts
    from database import get_db, rows_to_list
    from routers import services
    redis = fakeredis.FakeServer()
    monkeypatch.setattr(services.redis, "from_url", lambda url, **_: fakeredis.aioredis.FakeRedis(server=redis))

    class Site:
        down: dict = {}
        failed, unsent, sent = {}, [], []

        def answer(self, request):
            return httpx.Response(self.down.get(request.url.host, 200))

        def look(self, times=1):
            for _ in range(times):
                asyncio.run(alerts.look(self.failed, self.unsent))

        def log(self):
            with get_db() as db:
                return [(r["action"], r["target"]) for r in rows_to_list(db.execute(
                    "SELECT * FROM audit_log WHERE action LIKE 'service-%' ORDER BY id"))]

        def status(self, name):
            with get_db() as db:
                return db.execute("SELECT status FROM service_registry WHERE name=?", (name,)).fetchone()[0]

    site = Site()
    site.down, site.failed, site.unsent, site.sent, site.redis = {}, {}, [], [], redis
    site.free = 50      # GB, of 100
    monkeypatch.setattr(services.shutil, "disk_usage", lambda path: disk_usage(100e9, (100 - site.free) * 1e9, site.free * 1e9))
    with respx.mock(assert_all_called=False) as router:
        def hook(request):
            site.sent.append(json.loads(request.content)["text"])
            return httpx.Response(site.down.get("webhook", 200))
        router.route(host="chat.hospital.test").mock(side_effect=hook)
        router.route().mock(side_effect=site.answer)
        yield site


def test_a_restart_disturbs_nobody(site):
    site.down["hl7"] = 502
    site.look(4)
    site.down.clear()
    site.look(5)
    assert site.sent == site.log() == []


@pytest.mark.parametrize("code", [503, 302])        # an OpenELIS that is dead sends every request elsewhere
def test_somebody_is_told_once_when_a_service_is_down_then_back(site, code):
    site.down["hl7"] = code
    site.look(8)
    assert len(site.sent) == 1
    assert "https://his.hospital.test" in site.sent[0] and "hl7" in site.sent[0] and "down" in site.sent[0]
    assert site.status("hl7") == "degraded"
    site.down.clear()
    site.look(2)
    assert len(site.sent) == 2 and "hl7" in site.sent[1] and "down" not in site.sent[1]
    assert site.log() == [("service-down", "hl7"), ("service-up", "hl7")]


def test_the_bus_stops(site):
    site.redis.connected = False
    site.look(5)
    assert site.log() == [("service-down", "redis")]
    assert "redis has been down for 5 minutes (no answer)" in site.sent[0]


def test_the_disk_is_almost_full(site, client, auth_headers):
    """PostgreSQL and Redis stop on a full disk."""
    site.free = 10
    site.look(6)
    assert site.sent == []
    site.free = 9
    site.look(6)
    assert len(site.sent) == 1 and "almost full: 9 GB free of 100" in site.sent[0]
    site.free = 30
    site.look(2)
    assert len(site.sent) == 2 and "room again" in site.sent[1]
    assert site.log() == [("service-down", "disk"), ("service-up", "disk")]


def test_a_disk_that_cannot_be_read_does_not_stop_the_rest(site, monkeypatch):
    from routers import services
    monkeypatch.setattr(services.shutil, "disk_usage", lambda path: 1 / 0)
    site.down["hl7"] = 503
    site.look(5)
    assert sorted(site.log()) == [("service-down", "disk"), ("service-down", "hl7")]


def test_one_message_for_all_of_them(site):
    site.down |= {"hl7": 503, "mpi": 503}
    site.look(5)
    assert len(site.sent) == 1 and "hl7" in site.sent[0] and "mpi" in site.sent[0]


def test_the_admin_service_restarts_meanwhile(site):
    site.down["hl7"] = 503
    site.look(5)
    site.failed.clear()
    site.look(6)
    assert len(site.sent) == 1
    site.down.clear()
    site.look()
    assert len(site.sent) == 2


def test_the_message_is_sent_again_and_its_address_stays_secret(site, caplog):
    caplog.set_level(logging.WARNING)
    site.down |= {"hl7": 503, "webhook": 500}
    site.look(6)
    del site.down["webhook"]
    site.look(3)
    assert len(site.sent) == 3 and site.unsent == []
    assert "500" in caplog.text and "SECRET" not in caplog.text


def test_without_an_address_the_audit_log_still_has_it(site, monkeypatch):
    monkeypatch.setenv("OPENHIS_ALERT_WEBHOOK", "")
    site.down["hl7"] = 503
    site.look(5)
    assert site.sent == [] and site.log() == [("service-down", "hl7")]


def test_an_address_that_is_not_one_stops_the_start(monkeypatch):
    import alerts
    monkeypatch.setenv("OPENHIS_ALERT_WEBHOOK", "chat.hospital.test/hook")
    with pytest.raises(SystemExit, match="OPENHIS_ALERT_WEBHOOK"):
        alerts.webhook()
