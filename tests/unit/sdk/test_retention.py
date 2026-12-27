"""openhis_sdk.retention: AUDIT_RETENTION_DAYS and the daily deletion of old audit rows (T-21)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import openhis_sdk.retention as retention


@pytest.mark.parametrize("value, days", [(None, 0), ("", 0), ("0", 0), (" 2190 ", 2190)])
def test_everything_is_kept_unless_the_site_says_otherwise(monkeypatch, value, days):
    monkeypatch.delenv("AUDIT_RETENTION_DAYS", raising=False)
    if value is not None:
        monkeypatch.setenv("AUDIT_RETENTION_DAYS", value)
    assert retention.audit_retention_days() == days


@pytest.mark.parametrize("value", ["-1", "6y", "1.5", "99999999"])
def test_a_value_that_is_not_a_number_of_days_stops_the_service(monkeypatch, value):
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", value)
    with pytest.raises(SystemExit, match="AUDIT_RETENTION_DAYS"):
        retention.audit_retention_days()


def _run(monkeypatch, days, delete, rounds):
    """Run the loop for some rounds; returns the pauses it made."""
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)
        if len(pauses) == rounds:
            raise asyncio.CancelledError
    monkeypatch.setattr(retention.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(retention.prune_audit_log(days, delete))
    return pauses


def test_old_rows_go_at_the_start_and_then_every_day(monkeypatch):
    dates = []

    async def delete(before):
        dates.append(before)
        return 3
    assert _run(monkeypatch, 30, delete, rounds=2) == [86400, 86400]
    assert len(dates) == 2
    assert abs(datetime.now(timezone.utc) - timedelta(days=30) - dates[0]) < timedelta(minutes=1)


def test_a_failure_is_logged_and_tried_again(monkeypatch, caplog):
    calls = []

    async def delete(before):
        calls.append(before)
        raise OSError("disk full")
    _run(monkeypatch, 30, delete, rounds=2)
    assert len(calls) == 2
    assert "disk full" in caplog.text


def test_nothing_is_deleted_when_everything_is_kept():
    async def delete(before):
        raise AssertionError("must not be called")
    asyncio.run(retention.prune_audit_log(0, delete))
