"""An analysis that a restart interrupts is done again (DEF-094)."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

ORTHANC = "http://orthanc:8042"


def add_job(job_id: str, status: str) -> None:
    from database import get_db
    with get_db() as db:
        db.execute("INSERT INTO jobs (id,pipeline_id,orthanc_series_id,status) VALUES (?,'poc-xray',?,?)",
                   (job_id, f"series-{job_id}", status))


def rows(sql: str) -> list[tuple]:
    from database import get_db
    with get_db() as db:
        return [tuple(r) for r in db.execute(sql)]


def test_the_jobs_of_before_the_restart_run_again(fresh_db, monkeypatch):
    import main
    import runner
    ran = []

    async def run(job_id: str) -> None:
        ran.append(job_id)
    monkeypatch.setattr(runner, "run_job", run)
    monkeypatch.setattr(main, "_check_env", lambda: None)
    monkeypatch.setattr(main.bus_consumer, "consume_loop", AsyncMock())
    for job_id, status in (("a", "RUNNING"), ("b", "COMPLETED"), ("c", "PENDING"), ("d", "FAILED")):
        add_job(job_id, status)
    with TestClient(main.app) as client:
        client.get("/api/health")
    assert ran == ["a", "c"]


def test_what_the_interrupted_run_left_is_removed(fresh_db, tmp_path, monkeypatch):
    import runner
    monkeypatch.setattr(runner, "JOBS_DATA_DIR", str(tmp_path))
    add_job("a", "RUNNING")
    (tmp_path / "a" / "output").mkdir(parents=True)
    (tmp_path / "a" / "output" / "result.json").write_text('{"half": ')
    left, docker = MagicMock(), MagicMock()
    docker.containers.list.return_value = [left]
    docker.containers.run.return_value = MagicMock(id="new", **{
        "wait.return_value": {"StatusCode": 0}, "logs.return_value": b""})
    monkeypatch.setattr(runner.docker, "from_env", lambda: docker)

    runner._run_container_sync("a")

    left.remove.assert_called_once_with(force=True)
    assert list((tmp_path / "a" / "output").iterdir()) == []
    assert docker.containers.list.call_args.kwargs == {"all": True, "filters": {"label": "openhis.job=a"}}
    assert docker.containers.run.call_args.kwargs["labels"] == {"openhis.job": "a"}


@pytest.mark.asyncio
@respx.mock
async def test_a_job_waits_for_orthanc(fresh_db, tmp_path, monkeypatch):
    import runner
    monkeypatch.setattr(runner, "JOBS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "_run_container_sync", lambda _: ("cid", "ok", 0))
    monkeypatch.setattr(runner, "_process_output", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    add_job("a", "PENDING")
    respx.get(f"{ORTHANC}/series/series-a").mock(side_effect=[
        httpx.ConnectError("starting"), httpx.Response(503),
        httpx.Response(200, json={"Instances": ["i1", "i2"]}),
        httpx.Response(200, json={"Instances": ["i1", "i2"]})])
    respx.get(f"{ORTHANC}/instances/i1/file").respond(content=b"1")
    respx.get(f"{ORTHANC}/instances/i2/file").mock(side_effect=[
        httpx.ReadError("stopped"), httpx.Response(200, content=b"2")])

    await runner.run_job("a")

    assert rows("SELECT status FROM jobs WHERE id='a'") == [("COMPLETED",)]
    assert len(rows("SELECT filename FROM artifacts WHERE job_id='a'")) == 2      # and not 3
