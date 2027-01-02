"""
DEF-061: nobody could sign in to OpenMRS after a fresh installation.

The oauth2login module can add its page only while Tomcat starts, and OpenMRS
loads its modules after that when it installs itself or upgrades its database.
infra/openmrs/start.sh then starts it once more.
"""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[3]
SCRIPT = REPO_ROOT / "infra" / "openmrs" / "start.sh"
WEBAPP = "/usr/local/tomcat/webapps/openmrs/"


def _openmrs() -> dict:
    profile = yaml.safe_load((REPO_ROOT / "compose" / "profiles" / "emr.yml").read_text())
    return profile["services"]["openmrs"]


@pytest.fixture
def run(tmp_path):
    """Run start.sh with a pretend curl and startup.sh; returns (result, starts)."""
    starts = tmp_path / "starts"

    def _program(name: str, body: str) -> Path:
        path = tmp_path / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)
        return path

    def _run(startup: str, page: str, started: str = "exit 0"):
        startup_sh = _program("startup.sh", f"echo start >> {starts}\n{startup}")
        _program("curl", f"""case "$*" in
            *health/started*) {started};;
            *oauth2login*) {page};;
        esac""")
        script = SCRIPT.read_text().replace("/openmrs/startup.sh", str(startup_sh))
        script = script.replace("/openhis/", f"{SCRIPT.parent}/").replace(WEBAPP, f"{tmp_path}/")
        script = script.replace("sleep 5", "sleep 0.1")
        script = script.replace("/usr/local/tomcat/logs/", f"{tmp_path}/")
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=30,
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
        return result, starts.read_text().count("start")

    # Runs until it gets the signal, like the real one.
    _run.java = _program("java", "trap 'exit 0' TERM; while :; do sleep 0.1; done")
    return _run


def test_openmrs_is_started_again_when_the_sign_in_page_is_missing(run):
    """The second start here ends at once, so that the test ends."""
    first_only = f"[ $(wc -l < {run.java.parent}/starts) = 1 ] || exit 0"
    result, starts = run(startup=f"{first_only}\n{run.java} & sleep 0.3; wait $!",
                         page="sleep 0.5; printf 404")
    assert (result.returncode, starts) == (0, 2)


def test_openmrs_is_started_once_when_the_sign_in_page_is_there(run, tmp_path):
    result, starts = run(startup="sleep 1", page="printf 302")
    assert (result.returncode, starts) == (0, 1)
    # the page that ends the sessions of a deactivated user (DEF-075)
    assert (tmp_path / "close-sessions.jsp").exists()


def test_the_page_that_ends_sessions_is_there_after_the_second_start(run, tmp_path):
    """DEF-075: Tomcat unpacks OpenMRS again at each start, which removes the page."""
    up, page = tmp_path / "up", tmp_path / "close-sessions.jsp"
    result, starts = run(startup=f"""rm -f {page}; touch {up}
        [ $(wc -l < {tmp_path}/starts) = 1 ] || {{ sleep 1; exit 0; }}
        {run.java} & sleep 0.3; wait $!; rm {up}""",
                         started=f"[ -e {up} ]; exit", page="sleep 0.5; printf 404")
    assert (result.returncode, starts) == (0, 2)
    assert page.exists()


def test_the_names_that_are_searched_do_not_stay_in_a_file(run, tmp_path):
    """DEF-131: Tomcat keeps the address of each request, for ever."""
    log = tmp_path / "localhost_access_log.2027-01-02.txt"
    log.write_text("GET /openmrs/ws/rest/v1/patient?q=Durand")
    run(startup="sleep 1", page="printf 302")
    assert log.read_text() == ""


def test_a_failed_start_stops_the_container(run):
    """Docker restarts the container; waiting forever would hide the failure."""
    result, starts = run(startup="exit 3", page="printf 404", started="sleep 0.5; exit 7")
    assert (result.returncode, starts) == (3, 1)


def test_compose_uses_the_script_and_waits_for_the_sign_in_page():
    openmrs = _openmrs()
    assert openmrs["command"] == ["bash", "/openhis/start.sh"]
    for file in ("start.sh", "close-sessions.jsp"):
        assert f"../infra/openmrs/{file}:/openhis/{file}:ro" in openmrs["volumes"]
    assert "/openmrs/oauth2login" in openmrs["healthcheck"]["test"][1]
