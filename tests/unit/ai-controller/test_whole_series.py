"""An analysis gets every image of its series (DEF-096)."""
import asyncio
from unittest.mock import AsyncMock

import pytest


def add_job(status: str = "PENDING", images: int = 0, series: str = "ct") -> None:
    from database import get_db
    with get_db() as db:
        db.execute("INSERT INTO jobs (id,pipeline_id,orthanc_series_id,status) VALUES ('job-1','poc-ct',?,?)",
                   (series, status))
        db.executemany("INSERT INTO artifacts (job_id,direction,artifact_type,filename,rel_path,dicom_instance_uid)"
                       " VALUES ('job-1',?,'dicom','f','f',?)",
                       [("input", None)] * images + [("output", "1.2.made-by-the-pipeline")])


@pytest.mark.asyncio
async def test_a_job_waits_for_the_last_image(fresh_db, tmp_path, monkeypatch):
    import runner
    monkeypatch.setattr(runner, "JOBS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    arriving = [(["i1"], False), (["i1", "i2"], False), (["i1", "i2"], True),
                (["i1", "i2", "i3"], False), (["i1", "i2", "i3"], True)]     # one came during the download

    async def series(_: str) -> dict:
        images, stable = arriving.pop(0) if len(arriving) > 1 else arriving[0]
        return {"Instances": images, "IsStable": stable}
    monkeypatch.setattr(runner.oc, "get_series_metadata", series)
    monkeypatch.setattr(runner.oc, "get_instance_file", AsyncMock(side_effect=lambda i: i.encode()))
    add_job()

    await runner._prepare_input("job-1")

    files = sorted((tmp_path / "job-1" / "input").glob("*.dcm"))
    assert [f.read_bytes() for f in files] == [b"i1", b"i2", b"i3"]
    assert '"instance_count": 3' in (tmp_path / "job-1" / "input" / "input.json").read_text()


@pytest.mark.parametrize("status, analysed, uid, starts", [
    ("PENDING", 0, "1.2.3", False),                             # it has not read the series yet
    ("RUNNING", 3, "1.2.3", False),
    ("RUNNING", 2, "1.2.3", True),
    ("COMPLETED", 3, "1.2.3", False),
    ("COMPLETED", 2, "1.2.3", True),                            # the rest came after a power cut
    ("FAILED", 3, "1.2.3", True),
    ("COMPLETED", 2, "1.2.made-by-the-pipeline", False),        # or it would run without end
])
def test_only_a_later_image_starts_another_analysis(client, monkeypatch, status, analysed, uid, starts):
    import main
    from routers import jobs
    monkeypatch.setattr(jobs, "run_job", AsyncMock())
    monkeypatch.setattr(main.oc, "get_instance_metadata", AsyncMock(
        return_value={"ParentSeries": "ct", "MainDicomTags": {"SOPInstanceUID": uid}}))
    monkeypatch.setattr(main.oc, "get_series_metadata", AsyncMock(return_value={
        "MainDicomTags": {"Modality": "CT", "BodyPartExamined": "CHEST"}, "Instances": ["a", "b", "c"]}))
    add_job(status, analysed)
    r = client.post("/api/trigger-instance", json={"instance_id": "c"})
    assert r.status_code == 202, r.text
    assert len(client.get("/api/jobs").json()) == (2 if starts else 1)
