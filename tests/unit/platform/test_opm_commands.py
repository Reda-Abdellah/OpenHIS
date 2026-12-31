"""
The opm commands that talk to a running platform (T-19): status, config, upgrade.

`docker` is a script that writes down what it is asked. No container runs.
"""
import ast
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import nginx_gen
import opm

PLATFORM = Path(opm.__file__).parent


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """Puts a fake docker first on the PATH; returns how to script it and to read its calls."""
    calls = tmp_path / "calls"
    calls.touch()
    binary = tmp_path / "bin" / "docker"
    binary.parent.mkdir()
    monkeypatch.setenv("PATH", f"{binary.parent}:{os.environ['PATH']}")
    monkeypatch.setattr(opm, "_active_profiles", lambda: ["emr", "imaging"])

    class Docker:
        def does(self, script: str) -> None:
            binary.write_text(f'#!/bin/sh\necho "$*" >> {calls}\n{script}\n')
            binary.chmod(0o755)

        def calls(self) -> list[str]:
            return calls.read_text().splitlines()

    fake = Docker()
    fake.does("")
    return fake


def _opm(*args, **kwargs):
    return CliRunner().invoke(opm.cli, list(args), **kwargs)


# ── status ────────────────────────────────────────────────────────────────────

def test_status_shows_the_containers_of_the_active_profiles(docker):
    assert _opm("status").exit_code == 0
    (call,) = docker.calls()
    assert "profiles/emr.yml" in call and "profiles/imaging.yml" in call
    assert " ps " in call and " -a" in call      # a one-shot task that failed has stopped


def test_status_fails_when_docker_does(docker):
    docker.does("exit 1")
    assert _opm("status").exit_code == 1


# ── config ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args", [
    ["list"], ["get", "radiology_sla_hours"], ["set", "radiology_sla_hours", "two words"],
])
def test_config_runs_in_the_container_of_the_admin_service(docker, args):
    """It needs no token there: who can run a command in a container already has the server."""
    assert _opm("config", *args).exit_code == 0
    (call,) = docker.calls()
    assert call.endswith(" ".join(["exec -T admin python config_cli.py", *args]))


def test_config_fails_when_the_admin_service_does(docker):
    docker.does("exit 1")
    assert _opm("config", "list").exit_code == 1


# ── upgrade ───────────────────────────────────────────────────────────────────

def _starts(docker) -> dict[str, str]:
    return {call.split()[-1]: call for call in docker.calls() if " up " in call}


def test_upgrade_waits_until_a_service_is_healthy(docker):
    assert _opm("upgrade", "emr", "--timeout", "42").exit_code == 0
    start = _starts(docker)["openmrs"]
    assert "--wait" in start.split() and "--wait-timeout 42" in start


def test_upgrade_does_not_wait_for_a_task_that_ends(docker):
    """Compose reports a container that ended as a failure, even when it did its work."""
    assert _opm("upgrade", "emr").exit_code == 0
    services = yaml.safe_load((PLATFORM.parent / "compose/profiles/emr.yml").read_text())["services"]
    assert services["openmrs-init"]["restart"] == "no"
    assert "--wait" not in _starts(docker)["openmrs-init"]


def test_upgrade_builds_the_services_of_this_repository(docker):
    """`pull` has nothing for them: without a build, the old image would start again."""
    assert _opm("upgrade", "imaging").exit_code == 0
    assert "--build" in _starts(docker)["ris"].split()


def test_upgrade_asks_before_it_goes_on_without_a_healthy_service(docker):
    docker.does('case "$*" in *" up "*" openmrs-db") exit 1 ;; esac')
    result = _opm("upgrade", "emr", input="n\n")
    assert result.exit_code == 1
    assert "openmrs-db" in result.output
    assert "openmrs" not in _starts(docker)
    assert "Upgrade complete" not in result.output


def test_upgrade_says_which_services_it_left_behind(docker):
    docker.does('case "$*" in *" up "*" openmrs-db") exit 1 ;; esac')
    result = _opm("upgrade", "emr", input="y\n")
    assert "openmrs" in _starts(docker)
    assert result.exit_code == 1
    assert "Upgrade complete" not in result.output


@pytest.mark.parametrize("name", ["base", "emmr"])
def test_upgrade_refuses_what_it_cannot_upgrade(docker, name):
    result = _opm("upgrade", name)
    assert result.exit_code == 1
    assert docker.calls() == []


# ── time limits ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("module", ["opm.py", "nginx_gen.py"])
def test_every_command_says_how_long_it_may_take(module):
    tree = ast.parse((PLATFORM / module).read_text())
    runs = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
            and ast.unparse(node.func) == "subprocess.run"]
    assert runs
    assert [node.lineno for node in runs if "timeout" not in {k.arg for k in node.keywords}] == []


def test_a_docker_that_does_not_answer_ends_the_command(docker, monkeypatch):
    def hangs(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
    monkeypatch.setattr(subprocess, "run", hangs)
    assert _opm("status").exit_code == 2
    assert _opm("config", "list").exit_code == 2
    assert nginx_gen.reload_nginx() is False
