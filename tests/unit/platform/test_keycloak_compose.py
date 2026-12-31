"""Keycloak must keep its users, and run in production mode."""
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[3]


def _keycloak(path: str) -> dict:
    return yaml.safe_load((REPO_ROOT / path).read_text())["services"]["keycloak"]


def test_keycloak_keeps_its_accounts_in_postgresql():
    """Its default, a file (H2), is not meant for production."""
    keycloak = _keycloak("compose/base.yml")
    assert keycloak["environment"]["KC_DB"] == "postgres"
    assert keycloak["environment"]["KC_DB_URL"] == "jdbc:postgresql://postgres:5432/keycloak"
    # PostgreSQL accepts 100 connections in all, and Keycloak would take them.
    assert int(keycloak["environment"]["KC_DB_POOL_MAX_SIZE"]) <= 20
    # On an existing site, somebody has to create the database first.
    assert keycloak["depends_on"]["postgres-init"]["condition"] == "service_completed_successfully"
    # The file of version 0.7, for start.sh.
    assert "keycloak-data:/opt/keycloak/data" in keycloak["volumes"]
    assert keycloak["entrypoint"] == ["bash", "/opt/keycloak/start.sh"]
    assert "../infra/keycloak/start.sh:/opt/keycloak/start.sh:ro" in keycloak["volumes"]


@pytest.fixture
def start(tmp_path):
    """start.sh on a Keycloak that writes down what it is asked, and may stop at one command."""
    home = tmp_path / "keycloak"
    (home / "bin").mkdir(parents=True)
    kc = home / "bin" / "kc.sh"
    kc.write_text(f"""#!/bin/bash
echo "$1 ${{KC_DB%%-*}}" >> {tmp_path}/calls
case "$1" in
    export)
        file="${{KC_DB_URL#jdbc:h2:file:}}"; file="${{file%%;*}}.mv.db"
        mkdir "$3" && cp "$file" "$3/openhis-realm.json"
        echo "changed by the new version" > "$file" ;;
    import)
        # Version 26 creates this account, and stops because it was imported.
        [ -z "${{KC_BOOTSTRAP_ADMIN_USERNAME:-}}" ] || exit 1
        cp "$3/openhis-realm.json" {tmp_path}/postgresql ;;
esac
[ "$1" != "$STOP_AT" ]
""")
    kc.chmod(0o755)
    script = tmp_path / "start.sh"
    script.write_text((REPO_ROOT / "infra/keycloak/start.sh").read_text()
                      .replace("/opt/keycloak", str(home)))

    def run(stop_at="") -> tuple[int, list[str]]:
        (tmp_path / "calls").unlink(missing_ok=True)
        done = subprocess.run(["bash", str(script), "start", "--import-realm"], timeout=30,
                              env={"PATH": "/usr/bin:/bin", "KC_DB": "postgres",
                                   "KC_BOOTSTRAP_ADMIN_USERNAME": "admin", "STOP_AT": stop_at,
                                   "TMPDIR": str(tmp_path)})
        return done.returncode, (tmp_path / "calls").read_text().splitlines()

    run.old = home / "data" / "h2" / "keycloakdb.mv.db"
    run.moved = home / "data" / "h2-moved" / "keycloakdb.mv.db"
    run.postgresql = tmp_path / "postgresql"
    return run


def test_a_new_site_only_starts_keycloak(start):
    assert start() == (0, ["start postgres"])


def test_the_first_start_moves_the_accounts_of_an_existing_site(start):
    start.old.parent.mkdir(parents=True)
    start.old.write_text("accounts")

    assert start() == (0, ["export dev", "import postgres", "start postgres"])
    assert start.postgresql.read_text() == "accounts"
    assert start.moved.read_text() == "accounts" and not start.old.exists()
    assert start() == (0, ["start postgres"])       # once only


def test_the_admin_service_keeps_its_right_after_the_move(start):
    """Version 26 refuses a client without this scope: nobody could be deactivated."""
    client = '    "clientId" : "{}",\n    "enabled" : true,\n    "defaultClientScopes" : [ {}"roles" ],\n'
    names = ("hl7-sa", "openhis-platform", "openhis-spa")
    start.old.parent.mkdir(parents=True)
    start.old.write_text("".join(client.format(name, "") for name in names))
    assert start()[0] == 0
    assert start.postgresql.read_text() == "".join(
        client.format(name, '"kc-admin-api", ' if name == "openhis-platform" else "") for name in names)


@pytest.mark.parametrize("step", ["export", "import"])
def test_a_move_that_fails_begins_again(start, step):
    start.old.parent.mkdir(parents=True)
    start.old.write_text("accounts")

    code, calls = start(stop_at=step)
    assert code != 0 and calls[-1].startswith(step)     # Keycloak does not start without accounts
    assert start.old.exists()
    assert start() == (0, ["export dev", "import postgres", "start postgres"])


def test_keycloak_has_no_default_admin_password():
    """T-23: without a value in .env, the console opened with admin / admin."""
    value = _keycloak("compose/base.yml")["environment"]["KC_BOOTSTRAP_ADMIN_PASSWORD"]
    assert value.startswith("${KEYCLOAK_ADMIN_PASSWORD:?")     # Compose refuses to start


def test_keycloak_always_runs_in_production_mode():
    """DEF-078: a separate file asked for it, that `make up` and `opm` did not know."""
    commands = {service["command"][0]
                for path in (REPO_ROOT / "compose").rglob("*.yml")
                for name, service in (yaml.safe_load(path.read_text()).get("services") or {}).items()
                if name == "keycloak" and "command" in service}
    assert commands == {"start"}

    # It refuses --optimized without a build.
    keycloak = _keycloak("compose/base.yml")
    assert keycloak["command"] == ["start", "--import-realm"]
    # nginx and every service use http://keycloak:8080.
    assert keycloak["environment"]["KC_HTTP_ENABLED"] == "true"
