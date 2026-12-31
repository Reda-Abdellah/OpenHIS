"""What the admin API says about the profiles: it reads OPENHIS_PROFILES (DEF-091)."""
import pytest


def _profiles(client, auth_headers):
    rows = client.get("/api/platform/profiles", headers=auth_headers).json()
    return {row["name"]: row for row in rows}


@pytest.mark.parametrize("value, active", [
    ("emr, imaging", {"emr", "imaging"}), ("", set()),
])
def test_the_active_profiles_are_those_of_the_site(client, auth_headers, monkeypatch, value, active):
    monkeypatch.setenv("OPENHIS_PROFILES", value)
    assert {name for name, row in _profiles(client, auth_headers).items() if row["active"]} == active


def test_the_ram_is_that_of_the_active_profiles(client, auth_headers, monkeypatch):
    monkeypatch.setenv("OPENHIS_PROFILES", "emr")
    assert client.get("/api/platform/ram", headers=auth_headers).json() == {
        "active_profiles": ["emr"], "total_mb": 1536 + 2432, "total_gb": 3.9}


def test_the_description_of_a_profile_comes_from_its_compose_file(client, auth_headers):
    laboratory = _profiles(client, auth_headers)["laboratory"]
    assert laboratory["display_name"] != "Laboratory" and laboratory["nginx_routes"]


@pytest.mark.parametrize("path", ["/api/config", "/api/profiles/active", "/api/profiles/enable"])
def test_no_route_offers_what_has_no_effect(client, auth_headers, path):
    assert client.get(path, headers=auth_headers).status_code == 404
