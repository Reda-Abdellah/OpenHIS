"""T-20: a new service follows the service contract from its first minute."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "platform"))
import opm  # noqa: E402


@pytest.fixture
def new_service(tmp_path, monkeypatch):
    (tmp_path / "services").mkdir()
    monkeypatch.setattr(opm, "REPO_ROOT", tmp_path)
    result = CliRunner().invoke(opm.cli, ["add-service", "bed-board", "--profile", "analytics", "--port", "8099"])
    assert result.exit_code == 0, result.output
    return tmp_path / "services" / "bed-board", result.output


ASK = """
import sys
sys.path.insert(0, {auth!r})
import harness
harness.SERVICES_ROOT = __import__("pathlib").Path({root!r})
from fastapi.testclient import TestClient
with harness.isolated_service("bed-board", env={{"ROOT_PATH": ""}}) as app:
    client = TestClient(app, raise_server_exceptions=False)
    print(client.get("/api/health").json()["status"],
          client.get("/api/example").status_code,
          *(client.get("/api/example", headers=harness.auth_header([role])).status_code
            for role in ("patient", "admin")))
"""


def test_it_refuses_strangers_and_patients(new_service):
    folder, _ = new_service
    ask = ASK.format(auth=str(REPO_ROOT / "tests" / "auth"), root=str(folder.parent))
    proc = subprocess.run([sys.executable, "-c", ask], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["ok", "401", "403", "200"]


def test_it_does_not_start_without_keycloak(new_service):
    folder, _ = new_service
    start = "import asyncio, main\nasync def go():\n async with main.lifespan(main.app): pass\nasyncio.run(go())"
    proc = subprocess.run([sys.executable, "-c", start], cwd=folder, env={}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and "KEYCLOAK_URL" in proc.stderr


def test_its_files_are_those_of_the_other_services(new_service):
    folder, output = new_service
    manifest = json.loads((folder / "openhis.service.json").read_text())
    model = json.loads((REPO_ROOT / "services/hl7/openhis.service.json").read_text())
    assert manifest.keys() == model.keys()
    assert (manifest["port"], manifest["nginx_path"]) == (8099, "/bed-board/")

    dockerfile = (folder / "Dockerfile").read_text()
    assert "FROM python:3.11-slim" in dockerfile and dockerfile.count("constraints.txt") == 2
    assert 'ENTRYPOINT ["/openhis_sdk/without-root.sh"]' in dockerfile

    compose = yaml.safe_load((REPO_ROOT / "compose/profiles/analytics.yml").read_text())
    snippet = output[output.index("  bed-board:"):output.index("    2. ")]
    anchors = "x-logs: &logs {}\nx-logging: &logging {}\nservices:\n"
    service = yaml.safe_load(anchors + snippet)["services"]["bed-board"]
    model = compose["services"]["analytics"]
    assert model.keys() - service.keys() == {"volumes"}
    assert service["environment"]["KEYCLOAK_AUDIENCE"] == model["environment"]["KEYCLOAK_AUDIENCE"]
    assert yaml.safe_load(output[output.index("- { path"):output.index("    3. ")]) == [
        {"path": "/bed-board/", "upstream": "bed-board:8099"}]
    assert compose["x-openhis"]["nginx_routes"][0].keys() == {"path", "upstream"}


@pytest.mark.parametrize("name", ["../evil", "Token", "a b"])
def test_a_name_that_is_not_one_is_refused(new_service, name):
    result = CliRunner().invoke(opm.cli, ["add-service", name])
    assert result.exit_code != 0
    assert [p.name for p in (opm.REPO_ROOT / "services").iterdir()] == ["bed-board"]
