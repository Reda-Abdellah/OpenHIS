"""Months of analyses fill neither the disk (DEF-099) nor the memory (DEF-100)."""
import asyncio
import threading
import time
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def runner(fresh_db, tmp_path, monkeypatch):
    import runner
    monkeypatch.setattr(runner, "JOBS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(runner.oc, "get_series_metadata",
                        AsyncMock(return_value={"Instances": ["i1", "i2"], "IsStable": True}))
    monkeypatch.setattr(runner.oc, "get_instance_file", AsyncMock(return_value=b"image"))
    monkeypatch.setattr(runner.hub, "notify_pending", AsyncMock())
    return runner


def add_job(job_id: str, status: str = "PENDING") -> None:
    from database import get_db
    with get_db() as db:
        db.execute("INSERT INTO jobs (id,pipeline_id,orthanc_series_id,status) VALUES (?,'poc-ct','ct',?)",
                   (job_id, status))


def pipeline(jobs_dir, exit_code: int = 0):
    def run(job_id: str) -> tuple[str, str, int]:
        assert len(list((jobs_dir / job_id / "input").glob("*.dcm"))) == 2
        (jobs_dir / job_id / "output" / "result.json").write_text("{}")
        (jobs_dir / job_id / "output" / "mask.dcm").write_bytes(b"made by the pipeline")
        return "container", "", exit_code
    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code, status", [(0, "COMPLETED"), (1, "FAILED")])
async def test_the_copies_of_the_images_go_with_the_end_of_the_job(
        runner, client, tmp_path, monkeypatch, exit_code, status):
    monkeypatch.setattr(runner, "_run_container_sync", pipeline(tmp_path, exit_code))
    add_job("job-1")
    await runner.run_job("job-1")

    job = client.get("/api/jobs/job-1").json()
    assert job["status"] == status
    left = {str(f.relative_to(tmp_path)) for f in tmp_path.rglob("*") if f.is_file()}
    assert left == {"job-1/input/input.json", "job-1/output/result.json", "job-1/output/mask.dcm"}
    # Their list stays: a later image starts another analysis only if it is not in this one (DEF-096).
    assert len([a for a in job["artifacts"] if a["direction"] == "input"]) == 2


@pytest.mark.asyncio
async def test_the_copies_of_older_versions_go_at_the_start(runner, tmp_path):
    for job_id, status in ("done", "COMPLETED"), ("lost", "FAILED"), ("working", "RUNNING"):
        add_job(job_id, status)
        (tmp_path / job_id / "input").mkdir(parents=True)
        (tmp_path / job_id / "input" / "0001.dcm").write_bytes(b"image")
    runner.remove_old_images()
    assert [str(f.relative_to(tmp_path)) for f in tmp_path.rglob("*.dcm")] == ["working/input/0001.dcm"]


def test_a_deleted_job_leaves_no_file(runner, client, tmp_path):
    for job_id in "job-1", "job-2":
        add_job(job_id, "COMPLETED")
        (tmp_path / job_id / "output").mkdir(parents=True)
        (tmp_path / job_id / "output" / "result.json").write_text("{}")
    assert client.delete("/api/jobs/job-1").status_code == 204
    assert client.delete("/api/jobs/unknown").status_code == 204
    assert [d.name for d in tmp_path.iterdir()] == ["job-2"]


@pytest.mark.asyncio
async def test_a_morning_of_images_does_not_start_every_container_at_once(runner, tmp_path, monkeypatch):
    running, most, lock = set(), [], threading.Lock()

    def run(job_id: str) -> tuple[str, str, int]:
        with lock:
            running.add(job_id)
            most.append(len(running))
        time.sleep(0.02)
        with lock:
            running.discard(job_id)
        return pipeline(tmp_path)(job_id)
    monkeypatch.setattr(runner, "_run_container_sync", run)
    names = [f"job-{i}" for i in range(8)]
    for name in names:
        add_job(name)
    await asyncio.gather(*map(runner.run_job, names))
    assert max(most) == 2
    from database import get_db
    with get_db() as db:
        assert [r[0] for r in db.execute("SELECT DISTINCT status FROM jobs")] == ["COMPLETED"]


@pytest.mark.asyncio
async def test_a_pipeline_of_any_account_can_write_its_result(runner, tmp_path, monkeypatch):
    """T-24: the service is no longer root, and the image of a pipeline has an account of its own."""
    modes = {}

    def run(job_id: str) -> tuple[str, str, int]:
        modes.update({f.name: f.stat().st_mode & 0o007 for f in (tmp_path / job_id).iterdir()})
        return pipeline(tmp_path)(job_id)
    monkeypatch.setattr(runner, "_run_container_sync", run)
    add_job("job-1")
    await runner.run_job("job-1")
    assert modes == {"input": 0o005, "output": 0o007}
