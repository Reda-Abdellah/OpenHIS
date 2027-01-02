"""
Offline self-test for scripts/backup.sh and scripts/restore.sh.

No Docker daemon and no running stack required: both scripts support
--dry-run, which prints the exact command plan without executing anything.

The completeness tests are *config-driven*: the expected set of named volumes
and databases is parsed straight out of compose/base.yml +
compose/profiles/*.yml (and infra/postgres/init-databases.sh for the shared
postgres). Adding a `volumes:` entry or a new DB container to compose without
teaching backup.sh about it FAILS these tests.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKUP_SH = REPO_ROOT / "scripts" / "backup.sh"
RESTORE_SH = REPO_ROOT / "scripts" / "restore.sh"
COMPOSE_FILES = [REPO_ROOT / "compose" / "base.yml"] + sorted(
    (REPO_ROOT / "compose" / "profiles").glob("*.yml")
)
INIT_DATABASES_SH = REPO_ROOT / "infra" / "postgres" / "init-databases.sh"

# Volumes that backup.sh may intentionally skip (rebuildable artifacts).
SKIP_ALLOWLIST = {"openelis-lucene"}


# ── Compose parsing helpers (yaml.safe_load — no `docker compose config`) ────

def _load_compose() -> list[dict]:
    return [yaml.safe_load(f.read_text()) for f in COMPOSE_FILES]


def _declared_volumes() -> set[str]:
    vols: set[str] = set()
    for doc in _load_compose():
        vols |= set((doc.get("volumes") or {}).keys())
    return vols


def _service_env(cfg: dict) -> dict:
    env = cfg.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return env


def _database_services() -> dict[str, str]:
    """Services that declare a database via POSTGRES_DB / MYSQL_DATABASE."""
    found: dict[str, str] = {}
    for doc in _load_compose():
        for svc, cfg in (doc.get("services") or {}).items():
            env = _service_env(cfg)
            if "POSTGRES_DB" in env:
                found[svc] = "postgres"
            elif "MYSQL_DATABASE" in env:
                found[svc] = "mysql"
    return found


def _database_volumes() -> set[str]:
    """Named volumes mounted by the database services above (raw data dirs)."""
    db_services = _database_services()
    vols: set[str] = set()
    for doc in _load_compose():
        declared = set((doc.get("volumes") or {}).keys())
        for svc, cfg in (doc.get("services") or {}).items():
            if svc not in db_services:
                continue
            for mount in cfg.get("volumes") or []:
                if isinstance(mount, str):
                    src = mount.split(":", 1)[0]
                    if src in declared:
                        vols.add(src)
    return vols


def _shared_postgres_databases() -> set[str]:
    """orthanc (POSTGRES_DB) + every CREATE DATABASE in init-databases.sh."""
    base = yaml.safe_load((REPO_ROOT / "compose" / "base.yml").read_text())
    dbs = {_service_env(base["services"]["postgres"])["POSTGRES_DB"]}
    for line in INIT_DATABASES_SH.read_text().splitlines():
        if "CREATE DATABASE" in line:
            dbs.add(line.split("CREATE DATABASE", 1)[1].split("'")[0].strip())
    return dbs


# ── Script invocation ─────────────────────────────────────────────────────────

def _run_script(script: Path, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("OPENHIS_PROFILES", None)  # deterministic regardless of local .env
    env.pop("BACKUP_DIR", None)
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=60,
    )


@pytest.fixture(scope="module")
def hot_plan() -> str:
    proc = _run_script(BACKUP_SH, "--dry-run", "--all-profiles")
    assert proc.returncode == 0, f"backup.sh --dry-run failed:\n{proc.stderr}"
    return proc.stdout + proc.stderr


@pytest.fixture(scope="module")
def cold_plan() -> str:
    proc = _run_script(BACKUP_SH, "--dry-run", "--all-profiles", "--cold")
    assert proc.returncode == 0, f"backup.sh --cold --dry-run failed:\n{proc.stderr}"
    return proc.stdout + proc.stderr


def _covered(volume: str, plan: str) -> bool:
    # Either the volume is mounted by a backup container ("openhis_<vol>:")
    # or the plan explicitly documents logical-dump coverage for it.
    return f"openhis_{volume}:" in plan or f"volume {volume} covered" in plan


# ── Rights of the backups (DEF-081) ───────────────────────────────────────────

#: Answers every question of backup.sh, so that it writes each file for real.
FAKE_DOCKER = "#!/bin/sh\necho '1 rdb_bgsave_in_progress:0'\n"


def _backup_with(fake_docker: str, tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    """Run backup.sh for real, into tmp_path/backups, with this `docker` command."""
    (tmp_path / "bin").mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text(fake_docker)
    docker.chmod(0o755)
    return subprocess.run(
        # The rights a server gives to new files: readable by every account.
        ["bash", "-c", 'umask 022; exec bash "$@"', "_", str(BACKUP_SH), "--all-profiles", *args],
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=60,
        env={**os.environ, "PATH": f"{docker.parent}:{os.environ['PATH']}",
             "BACKUP_DIR": str(tmp_path / "backups")},
    )


@pytest.mark.parametrize("mode", [[], ["--cold", "--keycloak-export"]])
def test_no_other_account_can_read_a_backup(tmp_path: Path, mode: list[str]) -> None:
    proc = _backup_with(FAKE_DOCKER, tmp_path, *mode)
    assert proc.returncode == 0, proc.stderr
    backups = tmp_path / "backups"
    written = [backups, *backups.rglob("*")]
    assert "manifest.json" in {path.name for path in written}
    open_to_others = [str(p.relative_to(tmp_path)) for p in written if p.stat().st_mode & 0o077]
    assert not open_to_others


# ── Copies of the same moment (DEF-082) ───────────────────────────────────────

def test_the_two_databases_of_openelis_are_copied_together(tmp_path: Path) -> None:
    """OpenELIS writes a patient in both. Here each dump ends only if the other has started."""
    meet = f"""#!/bin/sh
echo '1 rdb_bgsave_in_progress:0'
case "$*" in
    *pg_dump*clinlims*)  me=clinlims; other=hapi_fhir ;;
    *pg_dump*hapi_fhir*) me=hapi_fhir; other=clinlims ;;
    *) exit 0 ;;
esac
touch "{tmp_path}/$me"
for _ in $(seq 50); do [ -e "{tmp_path}/$other" ] && exit 0; sleep 0.1; done
echo "$me was copied without $other" >&2
exit 1
"""
    proc = _backup_with(meet, tmp_path)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("database", ["clinlims", "hapi_fhir"])
def test_a_dump_that_fails_makes_the_backup_fail(tmp_path: Path, database: str) -> None:
    proc = _backup_with(FAKE_DOCKER + f'case "$*" in *pg_dump*{database}*) exit 1 ;; esac\n', tmp_path)
    assert proc.returncode != 0
    assert "Backup finished" not in proc.stdout


@pytest.mark.parametrize("database", sorted(_database_services()))
def test_a_database_that_is_stopped_makes_the_backup_fail(tmp_path: Path, database: str) -> None:
    """It used to be skipped: the patients were not in the backup, which ended like a good one (DEF-133)."""
    docker = f"""#!/bin/sh
echo "$*" >> "{tmp_path}/calls"
case "$*" in *"ps -q --status running {database}") exit 0 ;; esac
echo '1 rdb_bgsave_in_progress:0'
"""
    proc = _backup_with(docker, tmp_path)
    assert proc.returncode != 0
    assert database in proc.stderr and "--cold" in proc.stderr
    assert not (tmp_path / "backups").exists(), "half of a backup looks like a whole one"


def test_a_site_that_is_stopped_can_be_copied_cold(tmp_path: Path) -> None:
    proc = _backup_with("#!/bin/sh\nexit 0\n", tmp_path, "--cold")
    assert proc.returncode == 0, proc.stderr


def test_odoo_is_not_skipped_when_it_cannot_be_asked(tmp_path: Path) -> None:
    """Only a database that does not exist yet may be missing."""
    proc = _backup_with(FAKE_DOCKER.replace("echo", """case "$*" in *"datname='odoo'"*) exit 1 ;; esac\necho""", 1),
                        tmp_path)
    assert proc.returncode != 0
    assert "Backup finished" not in proc.stdout


def test_a_site_not_started_since_its_update_can_be_backed_up(tmp_path: Path) -> None:
    """Up to version 0.7, Keycloak had no database in PostgreSQL: its volume has the accounts."""
    docker = f"""#!/bin/sh
echo "$*" >> "{tmp_path}/calls"
case "$*" in
    *"datname='keycloak'"*) echo 0 ;;
    *"pg_dump"*" keycloak"*) exit 1 ;;
    *) echo '1 rdb_bgsave_in_progress:0' ;;
esac
"""
    proc = _backup_with(docker, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "keycloak-data" in proc.stderr
    assert "openhis_keycloak-data:" in (tmp_path / "calls").read_text()


def test_what_the_hub_has_sent_is_copied_before_the_rest(hot_plan: str) -> None:
    """The other way round, the hub would skip a patient that the restored MPI does not have."""
    first_dump = min(hot_plan.index(tool) for tool in ("pg_dump ", "mysqldump "))
    for volume in ("redis-data", "hub-audit"):
        assert hot_plan.index(f"openhis_{volume}:") < first_dump, volume


# ── Static checks ─────────────────────────────────────────────────────────────

def test_scripts_are_executable() -> None:
    for script in (BACKUP_SH, RESTORE_SH):
        assert script.exists(), f"{script} missing"
        assert os.access(script, os.X_OK), f"{script} is not executable (chmod +x)"


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_clean() -> None:
    proc = subprocess.run(
        ["shellcheck", "-x", str(BACKUP_SH), str(RESTORE_SH)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"shellcheck findings:\n{proc.stdout}{proc.stderr}"


# ── Backup plan completeness (config-driven) ─────────────────────────────────

def test_compose_declares_expected_volume_baseline() -> None:
    # Sanity guard: if compose parsing ever returns an empty/odd set the
    # completeness test below would pass vacuously.
    volumes = _declared_volumes()
    assert {"pg-data", "redis-data", "openmrs-mysql", "openelis-pg"} <= volumes
    assert len(volumes) >= 17


def test_hot_plan_covers_every_declared_volume(hot_plan: str) -> None:
    missing = {
        vol
        for vol in _declared_volumes() - SKIP_ALLOWLIST
        if not _covered(vol, hot_plan)
    }
    assert not missing, (
        f"backup.sh --dry-run does not cover compose volumes: {sorted(missing)} — "
        "a volume was added to compose without updating scripts/backup.sh"
    )


def test_hot_plan_includes_rebuildable_volume_by_default(hot_plan: str) -> None:
    assert "openhis_openelis-lucene:" in hot_plan


def test_skip_rebuildable_omits_lucene_volume() -> None:
    proc = _run_script(BACKUP_SH, "--dry-run", "--all-profiles", "--skip-rebuildable")
    assert proc.returncode == 0, proc.stderr
    assert "openhis_openelis-lucene:" not in proc.stdout + proc.stderr


def test_hot_plan_dumps_every_compose_database_service(hot_plan: str) -> None:
    dump_tool = {"postgres": "pg_dump", "mysql": "mysqldump"}
    for svc, engine in _database_services().items():
        lines = [ln for ln in hot_plan.splitlines() if f"exec -T {svc} " in ln]
        assert any(dump_tool[engine] in ln for ln in lines), (
            f"no {dump_tool[engine]} planned for compose DB service '{svc}' — "
            "a database container was added without updating scripts/backup.sh"
        )


def test_hot_plan_dumps_every_shared_postgres_database(hot_plan: str) -> None:
    pg_lines = [
        ln for ln in hot_plan.splitlines()
        if "exec -T postgres " in ln and "pg_dump" in ln
    ]
    assert any("pg_dumpall" in ln for ln in pg_lines), "missing pg_dumpall (roles)"
    for db in _shared_postgres_databases():
        assert any(db in ln for ln in pg_lines), (
            f"no pg_dump planned for shared-postgres database '{db}' — "
            "keep CORE_PG_DATABASES in scripts/backup.sh in sync with "
            "infra/postgres/init-databases.sh"
        )


def test_hot_plan_checkpoints_redis_before_tar(hot_plan: str) -> None:
    assert "BGSAVE" in hot_plan
    assert hot_plan.index("BGSAVE") < hot_plan.index("openhis_redis-data:"), (
        "redis-data must be tarred after the BGSAVE checkpoint"
    )


def test_cold_plan_tars_raw_database_volumes(cold_plan: str) -> None:
    raw_volumes = _database_volumes()
    assert raw_volumes, "could not derive DB volumes from compose"
    for vol in raw_volumes:
        assert f"openhis_{vol}:" in cold_plan, (
            f"--cold plan does not tar raw DB volume '{vol}'"
        )
    assert " down " in cold_plan or cold_plan.rstrip().endswith("down"), (
        "--cold must stop the stack before snapshotting raw volumes"
    )


def test_plans_never_use_ci_override(hot_plan: str, cold_plan: str) -> None:
    assert "overrides/ci.yml" not in hot_plan
    assert "overrides/ci.yml" not in cold_plan


# ── Restore plan (fixture-driven) ─────────────────────────────────────────────

FIXTURE_ARTIFACTS: dict[str, bytes] = {
    "volumes/redis-data.tgz": b"tgz-placeholder-redis",
    "volumes/orthanc-data.tgz": b"tgz-placeholder-orthanc",
    "sqlite/admin-data__admin.db": b"sqlite-placeholder",
    "db/postgres/globals.sql": b"-- roles",
    "db/postgres/orthanc.dump": b"PGDMP-orthanc",
    "db/openelis/clinlims.dump": b"PGDMP-clinlims",
    "db/odoo/odoo.dump": b"PGDMP-odoo",
    "db/openmrs/openmrs.sql": b"-- mysqldump",
    "config/.env": b"OPENHIS_PROFILES=emr\nPOSTGRES_PASSWORD=of-the-site\nAUDIT_RETENTION_DAYS=0\n",
    "config/tls.key": b"key",
}
SITE_ENV = FIXTURE_ARTIFACTS["config/.env"].decode()

# Each artifact must produce at least one restore command containing this token.
ARTIFACT_EXPECTED_TOKEN = {
    "volumes/redis-data.tgz": "openhis_redis-data:",
    "volumes/orthanc-data.tgz": "openhis_orthanc-data:",
    "sqlite/admin-data__admin.db": "openhis_admin-data:",
    "db/postgres/globals.sql": "globals.sql",
    "db/postgres/orthanc.dump": "orthanc.dump",
    "db/openelis/clinlims.dump": "clinlims.dump",
    "db/odoo/odoo.dump": "odoo.dump",
    "db/openmrs/openmrs.sql": "openmrs.sql",
    "config/.env": "install -m 600",
}


def _make_fixture_backup(root: Path) -> Path:
    backup_dir = root / "20260101T000000Z"
    sums: list[str] = []
    for rel, payload in FIXTURE_ARTIFACTS.items():
        path = backup_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        sums.append(f"{hashlib.sha256(payload).hexdigest()}  {rel}")
    (backup_dir / "SHA256SUMS").write_text("\n".join(sorted(sums)) + "\n")
    (backup_dir / "manifest.json").write_text(
        json.dumps({"backup_format": 1, "mode": "hot", "git_sha": "fixture"})
    )
    return backup_dir


def test_restore_dry_run_plans_one_command_per_artifact(tmp_path: Path) -> None:
    backup_dir = _make_fixture_backup(tmp_path)
    proc = _run_script(RESTORE_SH, "--dry-run", "--all-profiles", "--backup-env", str(backup_dir))
    plan = proc.stdout + proc.stderr
    assert proc.returncode == 0, f"restore.sh --dry-run failed:\n{plan}"
    assert "Checksums OK" in plan

    command_lines = [ln for ln in plan.splitlines() if ln.startswith("+ ")]
    for rel, token in ARTIFACT_EXPECTED_TOKEN.items():
        assert any(token in ln for ln in command_lines), (
            f"no restore command planned for artifact '{rel}' (token '{token}')"
        )

    # DBs restored only after their containers pass healthchecks.
    assert "--wait" in plan
    # Nothing of the databases that were there stays, their passwords included.
    drop = next(ln for ln in command_lines if "volume rm" in ln)
    assert all(f"openhis_{vol}" in drop for vol in _database_volumes())
    assert plan.index(" down") < plan.index(drop) < plan.index("--wait") < plan.index("orthanc.dump")
    # redis-data is restored while the stack is down, before `up -d`.
    assert plan.index("openhis_redis-data:") < plan.rindex("up -d")


@pytest.mark.parametrize("file, name", [
    ("db/postgres/orthanc.dump", "PostgreSQL"), ("db/openelis/clinlims.dump", "OpenELIS"),
    ("db/openmrs/openmrs.sql", "OpenMRS"), ("db/odoo/odoo.dump", "Odoo")])
def test_restore_says_which_database_is_not_in_the_backup(tmp_path: Path, file: str, name: str) -> None:
    """Up to 0.8.2, a database that was stopped was left out of the backup (DEF-133)."""
    backup_dir = _make_fixture_backup(tmp_path)
    args = ("--dry-run", "--all-profiles", str(backup_dir))
    assert "no copy of" not in _run_script(RESTORE_SH, *args).stderr
    (backup_dir / file).unlink()
    sums = backup_dir / "SHA256SUMS"
    sums.write_text("".join(x for x in sums.read_text().splitlines(True) if file not in x))
    proc = _run_script(RESTORE_SH, *args)
    assert proc.returncode == 0, proc.stderr
    assert f"no copy of {name}" in proc.stderr


def test_restore_refuses_on_bad_sha256(tmp_path: Path) -> None:
    backup_dir = _make_fixture_backup(tmp_path)
    (backup_dir / "db" / "postgres" / "orthanc.dump").write_bytes(b"TAMPERED")
    proc = _run_script(RESTORE_SH, "--dry-run", "--all-profiles", str(backup_dir))
    assert proc.returncode != 0, "restore.sh must refuse a tampered backup"
    combined = proc.stdout + proc.stderr
    assert "FAILED" in combined and "refusing to restore" in combined
    # Refusal must come before any planned command.
    assert "+ " not in proc.stdout


def test_restore_requires_valid_backup_dir(tmp_path: Path) -> None:
    proc = _run_script(RESTORE_SH, "--dry-run", str(tmp_path / "nope"))
    assert proc.returncode != 0

    empty = tmp_path / "empty"
    empty.mkdir()
    proc = _run_script(RESTORE_SH, "--dry-run", str(empty))
    assert proc.returncode != 0
    assert "manifest.json" in proc.stdout + proc.stderr


# ── Realm export of a cold backup (DEF-090) ──────────────────────────────────

def test_a_cold_backup_exports_the_realm_before_it_stops_keycloak(tmp_path: Path) -> None:
    docker_that_stops = f"""#!/bin/sh
case "$*" in
    *" down") touch "{tmp_path}/down" ;;
    *"ps -q"*|*"ps --"*|*" ps "*) [ -e "{tmp_path}/down" ] || echo keycloak ;;
    *"kc.sh export"*) [ ! -e "{tmp_path}/down" ] && touch "{tmp_path}/exported" ;;
esac
"""
    proc = _backup_with(docker_that_stops, tmp_path, "--cold", "--keycloak-export")
    assert proc.returncode == 0, proc.stderr
    assert "skipping realm export" not in proc.stderr + proc.stdout
    assert (tmp_path / "exported").exists() and (tmp_path / "down").exists()


# ── A new machine (ST-05) ────────────────────────────────────────────────────

class Machine:
    """A copy of the repository, with a `docker` and a `python` that only write down their calls."""

    def __init__(self, root: Path) -> None:
        self.root, self.calls = root / "openhis", root / "calls"
        for folder in ("scripts", "compose"):
            shutil.copytree(REPO_ROOT / folder, self.root / folder, symlinks=True)
        (root / "bin").mkdir()
        self.calls.touch()
        self.fail_on("nothing")
        self.backup = _make_fixture_backup(root)

    def fail_on(self, word: str) -> None:
        for name in ("docker", "python"):
            tool = self.root.parent / "bin" / name
            tool.write_text(f"""#!/bin/sh
echo "{name} $*" >> "{self.calls}"
case "$*" in *"{word}"*) exit 1 ;; esac
""")
            tool.chmod(0o755)

    def restore(self, *args: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "OPENHIS_PROFILES"}
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "restore.sh"), "--yes", *args, str(self.backup)],
            capture_output=True, text=True, timeout=60,
            env={**env, "PATH": f"{self.root.parent / 'bin'}:{os.environ['PATH']}"})


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def test_a_backup_has_the_settings_of_the_site(hot_plan: str, cold_plan: str) -> None:
    for plan in (hot_plan, cold_plan):
        for file in (".env", "infra/ssl/tls.crt", "infra/ssl/tls.key"):
            assert f"+ cp {file} " in plan


def test_a_new_machine_gets_the_settings_of_the_backup(machine: Machine) -> None:
    proc = machine.restore()
    assert proc.returncode == 0, proc.stderr
    env = machine.root / ".env"
    assert env.read_text() == SITE_ENV and env.stat().st_mode & 0o777 == 0o600
    assert (machine.root / "infra/ssl/tls.key").read_text() == "key"
    calls = machine.calls.read_text()
    assert calls.index("opm.py render-infra") < calls.index("opm.py nginx") < calls.index("docker ")
    assert "profiles/emr.yml" in calls and "profiles/erp.yml" not in calls


def test_other_passwords_are_a_question(machine: Machine) -> None:
    """`opm init` was run on the new machine, as the quickstart says."""
    env = machine.root / ".env"
    env.write_text(SITE_ENV.replace("of-the-site", "new"))
    proc = machine.restore()
    assert proc.returncode != 0 and "POSTGRES_PASSWORD" in proc.stderr
    assert "of-the-site" not in proc.stdout + proc.stderr
    assert machine.calls.read_text() == "" and "new" in env.read_text()

    for _ in range(2):   # the second time, .env is already the one of the backup
        assert machine.restore("--backup-env").returncode == 0
        assert env.read_text() == SITE_ENV
        assert "new" in (machine.root / ".env.before-restore.backup").read_text()


def test_another_setting_is_not_a_question(machine: Machine) -> None:
    env = machine.root / ".env"
    env.write_text(SITE_ENV.replace("DAYS=0", "DAYS=365"))
    assert machine.restore().returncode == 0
    assert "DAYS=365" in env.read_text()


def test_the_configuration_files_are_made_at_the_next_try(machine: Machine) -> None:
    machine.fail_on("render-infra")
    proc = machine.restore()
    assert proc.returncode != 0 and "Nothing is restored" in proc.stderr
    assert "docker" not in machine.calls.read_text()
    machine.fail_on("nothing")
    assert machine.restore().returncode == 0
    assert machine.calls.read_text().count("render-infra") == 2


def test_an_old_backup_needs_the_env_of_the_site(machine: Machine) -> None:
    shutil.rmtree(machine.backup / "config")
    sums = machine.backup / "SHA256SUMS"
    sums.write_text("".join(ln for ln in sums.read_text().splitlines(True) if "config/" not in ln))
    proc = machine.restore()
    assert proc.returncode != 0 and "no .env" in proc.stderr
    assert machine.calls.read_text() == ""


@pytest.mark.parametrize("word, name", [("template1", "orthanc.dump"), ("mysql -u root openmrs", "openmrs.sql")])
def test_nobody_works_on_half_of_the_data(machine: Machine, word: str, name: str) -> None:
    machine.fail_on(word)
    proc = machine.restore()
    assert proc.returncode != 0 and name in proc.stderr
    assert "Restore complete" not in proc.stdout
    assert not machine.calls.read_text().rstrip().endswith("up -d")


@pytest.mark.parametrize("line, files", [
    ("OPENHIS_PROFILES=", 0), ("OPENHIS_PROFILES=emr,erp", 2), ("OTHER=1", 5)])
def test_no_profile_is_not_every_profile(machine: Machine, line: str, files: int) -> None:
    """DEF-098: `opm init` writes an empty line for a site with `base` alone."""
    shutil.copy(REPO_ROOT / "Makefile", machine.root)
    (machine.root / ".env").write_text(line + "\n")
    env = {k: v for k, v in os.environ.items() if k != "OPENHIS_PROFILES"}
    for command in (["make", "-n", "ps"], ["bash", "scripts/backup.sh", "--dry-run"]):
        proc = subprocess.run(command, capture_output=True, text=True, cwd=machine.root, env=env, timeout=60)
        assert proc.returncode == 0, proc.stderr
        composed = next(ln for ln in proc.stdout.splitlines() if "docker compose" in ln)
        assert composed.count("compose/profiles/") == files, composed
