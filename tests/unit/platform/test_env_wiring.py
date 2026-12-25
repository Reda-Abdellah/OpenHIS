"""
The secrets written by `opm init` must reach the containers.

- Compose resolves `.env` next to the FIRST -f file (compose/base.yml), not in
  the working directory: compose/.env is a link to the repo-root .env.
- The shared Postgres init script must work for any POSTGRES_USER and give the
  mpi role the password the mpi service connects with.
- `opm demo-render` must not render a realm that contradicts an existing .env.
"""
import os
from pathlib import Path

import yaml
from click.testing import CliRunner

import infra_render
import opm

REPO_ROOT = Path(__file__).parents[3]
INIT_SH = REPO_ROOT / "infra" / "postgres" / "init-databases.sh"


def _base_service(name: str) -> dict:
    return yaml.safe_load((REPO_ROOT / "compose" / "base.yml").read_text())["services"][name]


def test_compose_reads_the_repo_root_env_file():
    link = REPO_ROOT / "compose" / ".env"
    assert link.is_symlink(), "compose/.env must be a link, never a copy holding secrets"
    assert os.readlink(link) == "../.env"


def test_mpi_role_gets_the_password_the_mpi_service_uses():
    default = "${MPI_DB_PASS:-mpi}"
    assert f"mpi:{default}@postgres" in _base_service("mpi")["environment"]["MPI_DATABASE_URL"]
    assert _base_service("postgres")["environment"]["MPI_DB_PASS"] == default
    script = INIT_SH.read_text()
    assert "$MPI_DB_PASS" in script
    assert "PASSWORD 'mpi'" not in script


def test_init_script_does_not_assume_a_postgres_user_name():
    script = INIT_SH.read_text()
    assert "TO orthanc" not in script
    # psql defaults to a database named after the user, which does not exist
    # when POSTGRES_USER differs from POSTGRES_DB.
    assert script.count("psql -v ON_ERROR_STOP=1") == script.count("--dbname")


def test_demo_render_refuses_to_contradict_an_existing_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("RIS_KC_CLIENT_SECRET=a-secret-from-opm-init\n")
    monkeypatch.setattr(opm, "ENV_FILE", env_file)
    rendered = []
    monkeypatch.setattr(opm, "render_templates", lambda *a, **k: rendered.append(a) or [])

    result = CliRunner().invoke(opm.cli, ["demo-render"])

    assert result.exit_code == 1
    assert rendered == []
    assert "RIS_KC_CLIENT_SECRET" in result.output
    assert "a-secret-from-opm-init" not in result.output


def test_demo_render_accepts_an_env_with_the_demo_values(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENHIS_PROFILES=emr\n"
        f"RIS_KC_CLIENT_SECRET={infra_render.DEV_DEFAULTS['RIS_KC_CLIENT_SECRET']}\n"
    )
    monkeypatch.setattr(opm, "ENV_FILE", env_file)
    monkeypatch.setattr(opm, "render_templates", lambda *a, **k: [])

    assert CliRunner().invoke(opm.cli, ["demo-render"]).exit_code == 0
