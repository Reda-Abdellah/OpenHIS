"""T-21: with AUDIT_RETENTION_DAYS, the admin service deletes the old rows of its audit log."""
import time

import pytest
from fastapi.testclient import TestClient


def _rows():
    from database import get_db
    with get_db() as db:
        return [tuple(r) for r in db.execute("SELECT admin_user, action, detail FROM audit_log ORDER BY id")]


@pytest.fixture
def old_and_new(admin_env, monkeypatch):
    monkeypatch.setenv("KEYCLOAK_URL", "http://keycloak.test")
    from database import audit, get_db
    audit("alice", "old")
    audit("alice", "new")
    with get_db() as db:
        db.execute("UPDATE audit_log SET created_at=datetime('now', '-3 days') WHERE action='old'")


def _start(wait=0.3):
    """Start the service, until the deletion is in the log or for this time."""
    from main import app
    deadline = time.monotonic() + wait
    with TestClient(app):
        while time.monotonic() < deadline and "audit-pruned" not in [r[1] for r in _rows()]:
            time.sleep(0.02)


def test_the_old_rows_go_and_the_deletion_leaves_a_trace(old_and_new, monkeypatch):
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "1")
    _start(wait=30)
    (kept, trace) = _rows()
    assert kept[1] == "new"
    assert trace[:2] == ("system", "audit-pruned") and trace[2].startswith("1 row")


@pytest.mark.parametrize("days", ["", "0", "4"])
def test_the_rows_stay(old_and_new, monkeypatch, days):
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", days)
    _start()
    assert [r[1] for r in _rows()] == ["old", "new"]
