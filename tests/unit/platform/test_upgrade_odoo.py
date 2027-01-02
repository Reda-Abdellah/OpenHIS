"""scripts/upgrade-odoo.sh converts a copy of the database, and only then puts it in place."""
import fcntl
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# A server with one database, of the version in $STATE/version. $BREAKS: the call that fails.
DOCKER = r"""#!/bin/bash
echo "$*" >> "$STATE/calls"
touch "$STATE/old" "$STATE/missing" "$STATE/taken"
[[ "$*" != *"$BREAKS"* ]] || { echo "ParseError" | tee /dev/stderr; exit 1; }
case "$*" in
    *"NOT datallowconn"*)              cat "$STATE/old" ;;
    *"SELECT 1 FROM pg_database"*)     cat "$STATE/taken" ;;
    *RENAME*)                          echo 19 > "$STATE/version" ;;
    *"name = 'openhis_auth'"*)         echo installed ;;
    *"test -d "*)                      [[ -e "$STATE/files_left" ]] ;;
    *"SELECT split_part"*)             cat "$STATE/version" ;;
    *string_agg*)                      cat "$STATE/missing" ;;
    *" ps -q odoo-db")                 echo abc ;;
    inspect*)                          echo openhis_openhis-net ;;
esac
"""


@pytest.fixture
def server(tmp_path):
    """Returns a function that runs the script, and gives its result and the calls to docker."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/docker").write_text(DOCKER)
    (tmp_path / "bin/docker").chmod(0o755)

    def run(*args: str, version: str = "17", breaks: str = "nothing", **state: str):
        for name, value in {"version": version, **state}.items():
            (tmp_path / name).write_text(value)
        done = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts/upgrade-odoo.sh"), *args], capture_output=True, text=True, timeout=30,
            env={**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "STATE": str(tmp_path),
                 "BREAKS": breaks, "TMPDIR": str(tmp_path)})
        calls = tmp_path / "calls"
        return done, calls.read_text() if calls.exists() else ""

    return run


def _conversions(calls: str) -> list[str]:
    return re.findall(r"openhis-odoo-upgrade:(\d+) odoo -d odoo_new ", calls)


@pytest.mark.parametrize("version, steps", [("17", ["18", "19"]), ("18", ["19"])])
def test_it_converts_a_copy_then_puts_it_in_place(server, version, steps):
    done, calls = server(version=version)
    assert done.returncode == 0, done.stderr
    assert _conversions(calls) == steps
    # openhis_auth: without it, Odoo lets in whoever has an account there, whatever the Keycloak roles.
    order = ["stop odoo", 'CREATE DATABASE "odoo_new" TEMPLATE "odoo"', "openupgrade_framework", "-i openhis_auth",
             "RENAME", "mv odoo odoo_"]
    assert [calls.index(step) for step in order] == sorted(calls.index(step) for step in order)
    assert 'DROP DATABASE "odoo' not in calls
    # In one call, which Postgres does completely or not at all: never a moment without a database.
    assert re.search(rf"""-c ALTER DATABASE "odoo" RENAME TO "odoo_{version}";\s+ALTER DATABASE "odoo_{version}" """
                     r"""ALLOW_CONNECTIONS false;\s+ALTER DATABASE "odoo_new" RENAME TO "odoo"\n""", calls)


@pytest.mark.parametrize("state", [{"breaks": "upgrade:18 odoo"}, {"breaks": "upgrade:19 odoo"}, {"missing": "my_own_app"},
                                   {"breaks": "-i openhis_auth"}])
def test_a_conversion_that_fails_leaves_the_database_as_it_was(server, state):
    done, calls = server(**state)
    assert done.returncode != 0
    assert "Its database is as before" in done.stderr
    assert state.get("missing", "ParseError") in done.stderr
    assert "RENAME" not in calls
    assert calls.rindex('DROP DATABASE IF EXISTS "odoo_new"') > calls.rindex("openupgrade_framework")


def test_interrupted_after_the_renames_it_keeps_the_files_and_ends_the_next_time(server):
    done, calls = server(breaks="mv odoo odoo_17")
    assert done.returncode != 0
    assert "Run `make upgrade-odoo` again" in done.stderr and "as before" not in done.stderr
    assert "rm -rf /var/lib/odoo/.local/share/Odoo/filestore/odoo_new" not in calls[calls.index("RENAME"):]

    for args in [(), ("--delete-old",)]:
        done, calls = server(*args, version="19", old="odoo_17", files_left="")
        assert done.returncode == 0, done.stderr
        assert "mv odoo odoo_17" in calls[calls.rindex("test -d"):]
        assert 'DROP DATABASE "odoo_17"' not in calls


def test_two_conversions_do_not_run_at_the_same_time(server):
    with open(REPO_ROOT / "scripts/upgrade-odoo.sh") as script:
        fcntl.flock(script, fcntl.LOCK_EX)
        done, calls = server()
    assert done.returncode != 0
    assert "already running" in done.stderr
    assert not calls


@pytest.mark.parametrize("state, says", [
    ({"version": "19"}, "already"), ({"version": "16"}, "cannot convert"), ({"taken": "1"}, "the name odoo_17")])
def test_it_stops_odoo_only_when_it_can_convert(server, state, says):
    done, calls = server(**state)
    assert says in done.stdout + done.stderr
    assert "stop odoo" not in calls


def test_the_database_of_before_goes_on_request_only(server):
    done, calls = server("--delete-old", version="19", old="odoo_17")
    assert done.returncode == 0, done.stderr
    assert 'DROP DATABASE "odoo_17"' in calls
    assert 'DROP DATABASE "odoo"' not in calls


def test_the_database_of_before_stays_when_odoo_is_not_converted(server):
    done, calls = server("--delete-old", version="17", old="odoo_17")
    assert done.returncode != 0
    assert "DROP" not in calls
