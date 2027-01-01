"""Integration Hub — audit log endpoint tests."""
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest


class TestAuditEndpoint:
    def test_audit_returns_200(self, client):
        r = client.get("/api/audit")
        assert r.status_code == 200

    def test_audit_has_required_fields(self, client):
        r = client.get("/api/audit")
        j = r.json()
        assert "count"             in j
        assert "events"            in j
        assert "retry_queue_depth" in j

    def test_audit_empty_on_fresh_start(self, client):
        r = client.get("/api/audit")
        assert r.json()["count"] == 0
        assert r.json()["events"] == []

    def test_audit_pagination_params_accepted(self, client):
        r = client.get("/api/audit?limit=10&offset=0")
        assert r.status_code == 200

    def test_audit_filter_by_event_type(self, client):
        r = client.get("/api/audit?event_type=patient_synced")
        assert r.status_code == 200

    def test_audit_filter_by_resource_type(self, client):
        r = client.get("/api/audit?resource_type=Patient")
        assert r.status_code == 200

    def test_audit_limit_out_of_range_rejected(self, client):
        r = client.get("/api/audit?limit=999")
        assert r.status_code == 422   # FastAPI validation

    def test_audit_negative_offset_rejected(self, client):
        r = client.get("/api/audit?offset=-1")
        assert r.status_code == 422


class TestRetention:
    """T-21: with AUDIT_RETENTION_DAYS, the hub deletes the old rows of its audit log."""

    @staticmethod
    def _rows_after_start(tmp_path, monkeypatch, request, days, wait=0.5):
        """Start the hub, until the deletion is in the log or for this time."""
        monkeypatch.setenv("AUDIT_RETENTION_DAYS", days)
        path = tmp_path / "hub-audit.db"
        old = datetime.now(timezone.utc) - timedelta(days=3)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,"
                       " event_type TEXT NOT NULL, resource_type TEXT, resource_id TEXT, direction TEXT,"
                       " status TEXT NOT NULL, detail TEXT, attempts INTEGER)")
            for name, ts in (("old", old), ("new", datetime.now(timezone.utc))):
                db.execute("INSERT INTO audit_events(ts,event_type,status) VALUES(?,?,'ok')",
                           (ts.isoformat(), name))
        client = request.getfixturevalue("client")      # starts the hub
        deadline = time.monotonic() + wait
        while True:
            rows = client.get("/api/audit").json()["events"]
            if "audit_pruned" in {r["event_type"] for r in rows} or time.monotonic() > deadline:
                break
            time.sleep(0.01)
        return {r["event_type"]: r["detail"] for r in rows}

    def test_the_old_rows_go_and_the_deletion_leaves_a_trace(self, tmp_path, monkeypatch, request):
        rows = self._rows_after_start(tmp_path, monkeypatch, request, "1", wait=30)
        assert set(rows) == {"new", "audit_pruned"}
        assert rows["audit_pruned"].startswith("1 row")

    @pytest.mark.parametrize("days", ["", "0", "4"])
    def test_the_rows_stay(self, tmp_path, monkeypatch, request, days):
        assert set(self._rows_after_start(tmp_path, monkeypatch, request, days)) == {"old", "new"}


def test_a_row_that_cannot_be_written_is_seen(client, monkeypatch, caplog):
    """T-31: it was lost without a word. The synchronisation itself must go on."""
    import asyncio

    from app.db import audit
    monkeypatch.setattr(audit, "AUDIT_DB_PATH", "/no-such-folder/audit.db")
    asyncio.run(audit.log_event("synced", "Patient", "PAT-1", status="ok"))
    assert [r.levelname for r in caplog.records if "Audit row lost" in r.getMessage()
            and "Patient/PAT-1" in r.getMessage()] == ["ERROR"]
