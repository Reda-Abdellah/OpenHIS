"""Keycloak must keep its users, and the production override must work."""
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[3]


def _keycloak(path: str) -> dict:
    return yaml.safe_load((REPO_ROOT / path).read_text())["services"]["keycloak"]


def test_keycloak_keeps_its_database():
    """Recreating the container used to erase every user created on site."""
    assert "keycloak-data:/opt/keycloak/data" in _keycloak("compose/base.yml")["volumes"]


def test_keycloak_has_no_default_admin_password():
    """T-23: without a value in .env, the console opened with admin / admin."""
    value = _keycloak("compose/base.yml")["environment"]["KEYCLOAK_ADMIN_PASSWORD"]
    assert value.startswith("${KEYCLOAK_ADMIN_PASSWORD:?")     # Compose refuses to start


def test_production_override_can_start():
    """Checked on Keycloak 24: it refuses --optimized without a build, and
    KC_HOSTNAME together with the KC_HOSTNAME_URL of base.yml."""
    production = _keycloak("compose/overrides/production.yml")
    env = {**_keycloak("compose/base.yml")["environment"], **production["environment"]}
    assert production["command"] == ["start", "--import-realm"]
    assert "KC_HOSTNAME" not in env
    assert "localhost" not in env["KC_HOSTNAME_URL"]
    # nginx and every service use http://keycloak:8080.
    assert env["KC_HTTP_ENABLED"] == "true"


def test_production_override_works_with_any_profile():
    """DEF-077: it also described Orthanc, of the imaging profile. The other sites got a
    broken Orthanc, and the documented command replaced a working one by it."""
    services = [set(yaml.safe_load((REPO_ROOT / path).read_text())["services"])
                for path in ("compose/overrides/production.yml", "compose/base.yml")]
    assert services[0] <= services[1]
