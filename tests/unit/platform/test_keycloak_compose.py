"""Keycloak must keep its users, and run in production mode."""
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


def test_keycloak_always_runs_in_production_mode():
    """DEF-078: a separate file asked for it, that `make up` and `opm` did not know."""
    commands = {service["command"][0]
                for path in (REPO_ROOT / "compose").rglob("*.yml")
                for name, service in (yaml.safe_load(path.read_text()).get("services") or {}).items()
                if name == "keycloak" and "command" in service}
    assert commands == {"start"}

    # Checked on Keycloak 24: it refuses --optimized without a build, and
    # KC_HOSTNAME together with KC_HOSTNAME_URL.
    keycloak = _keycloak("compose/base.yml")
    assert keycloak["command"] == ["start", "--import-realm"]
    assert "KC_HOSTNAME" not in keycloak["environment"]
    # nginx and every service use http://keycloak:8080.
    assert keycloak["environment"]["KC_HTTP_ENABLED"] == "true"
