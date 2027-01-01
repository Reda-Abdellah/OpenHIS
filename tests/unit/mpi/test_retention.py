"""T-21: with AUDIT_RETENTION_DAYS, the MPI deletes the old rows of its audit log, and no patient."""
import time

import pytest


@pytest.fixture
def old_and_new(db):
    with db() as conn:
        conn.execute("INSERT INTO master_patients(id,mrn,lastname,firstname) VALUES('p1','M1','Old','Patient')")
        conn.execute("UPDATE master_patients SET createdat=(NOW() - INTERVAL '3 days')::TEXT")
        conn.execute("INSERT INTO audit_log(master_id,action,createdat)"
                     " VALUES('p1','old',(NOW() - INTERVAL '3 days')::TEXT)")
        conn.execute("INSERT INTO audit_log(master_id,action) VALUES('p1','new')")


def _start_then_read(db, wait=0.4):
    """Start the service, until the deletion is in the log or for this time."""
    from fastapi.testclient import TestClient
    from main import app
    deadline = time.monotonic() + wait
    with TestClient(app):
        while time.monotonic() < deadline:
            time.sleep(0.02)
            with db() as conn:
                if conn.execute("SELECT 1 FROM audit_log WHERE action='audit-pruned'").fetchone():
                    break
    with db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM master_patients").fetchone()["n"] == 1
        return conn.execute("SELECT action, performed_by, details FROM audit_log ORDER BY id").fetchall()


def test_the_old_rows_go_and_the_deletion_leaves_a_trace(db, old_and_new, monkeypatch):
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "1")
    kept, trace = _start_then_read(db, wait=30)
    assert kept["action"] == "new"
    assert (trace["action"], trace["performed_by"]) == ("audit-pruned", "system")
    assert trace["details"].startswith("1 row")


@pytest.mark.parametrize("days", ["", "0", "4"])
def test_the_rows_stay(db, old_and_new, monkeypatch, days):
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", days)
    assert [r["action"] for r in _start_then_read(db)] == ["old", "new"]
