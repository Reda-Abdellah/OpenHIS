"""`opm config` runs services/admin/config_cli.py in the container of the admin service (T-19)."""
import pytest


@pytest.fixture
def config_cli(admin_env):
    import sys
    sys.modules.pop("config_cli", None)
    import config_cli
    return config_cli


def test_set_then_get_then_list(config_cli, capsys):
    config_cli.main(["set", "radiology_sla_hours", "12"])
    config_cli.main(["get", "radiology_sla_hours"])
    config_cli.main(["list"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["  radiology_sla_hours = 12"] * 2
    assert "  radiology_sla_hours = 12" in lines[2:] and "  session_timeout_hours = 24" in lines[2:]


def test_a_change_is_in_the_audit_log(config_cli):
    from database import get_db
    config_cli.main(["set", "radiology_sla_hours", "12"])
    with get_db() as db:
        row = db.execute("SELECT * FROM audit_log WHERE action='config-changed'").fetchone()
    assert (row["admin_user"], row["target"]) == ("opm", "radiology_sla_hours")


def test_an_unknown_key_is_an_error(config_cli):
    with pytest.raises(SystemExit) as error:
        config_cli.main(["get", "no_such_key"])
    assert "no_such_key" in str(error.value)
