"""
Async job runner.

Flow per job:
  Imaging:
    1. Resolve series → download all DICOM instances to /data/jobs/{id}/input/
    2. Write input.json with DICOM metadata
    3. docker run, with the files of this job only
    4. Parse /data/jobs/{id}/output/result.json
    5. Register output artifacts in DB
    6. Apply auto-saveback if rule says so
    7. Delete the downloaded images: Orthanc has them

  Clinical (lab_result, emr_event, …):
    1. Write payload-only input.json (with the result, for a lab_result)
    2. docker run (same as imaging)
    3. Parse result.json (same as imaging)
    — No DICOM download, no saveback

  Then the integration-hub is told (hub.py).
"""
import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import docker
import docker.errors
import httpx
from docker.types import Mount
from docker.utils import version_lt

import hub
import orthanc_client as oc
from database import get_db, is_demonstration, rows_to_list
from openhis_sdk.retry import with_retry

log = logging.getLogger("runner")

JOBS_DATA_DIR    = os.environ.get("JOBS_DATA_DIR", "/data/jobs")
JOBS_VOLUME      = os.environ.get("JOBS_VOLUME_NAME", "openhis_ai-jobs")
CONTAINER_TIMEOUT = int(os.environ.get("CONTAINER_TIMEOUT_S", "300"))
SERIES_POLL_S    = 5

# Container hardening (T-02). Only images on the allowlist may be spawned,
# and every pipeline container runs with hard resource limits.
# The default covers all four seeded pipelines (database.py): the two imaging
# POCs plus the bus-triggered clinical POCs (lab-risk, emr-alert).
POC_ALLOWED_IMAGES: frozenset[str] = frozenset(
    img.strip()
    for img in os.environ.get(
        "POC_ALLOWED_IMAGES",
        "openhis/poc-xray:latest,openhis/poc-ct:latest,"
        "openhis/poc-lab-risk:latest,openhis/poc-emr-alert:latest",
    ).split(",")
    if img.strip()
)
# Never the one of the services: Orthanc and the FHIR store of OpenELIS trust it (DEF-126).
POC_NETWORK      = os.environ.get("POC_NETWORK", "none")
POC_MEM_LIMIT    = os.environ.get("POC_MEM_LIMIT", "2g")
POC_PIDS_LIMIT   = int(os.environ.get("POC_PIDS_LIMIT", "256"))
POC_CPU_LIMIT    = float(os.environ.get("POC_CPU_LIMIT", "2"))
# The other jobs wait: each container can take POC_MEM_LIMIT.
_free_slots      = asyncio.Semaphore(int(os.environ.get("POC_MAX_PARALLEL", "2")))
CONTAINER_LOG_TAIL = 1000

# job_id becomes a path segment under JOBS_DATA_DIR — keep it filename-safe.
_JOB_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _validate_job_id(job_id: str) -> str:
    """Reject job ids that could escape JOBS_DATA_DIR (path traversal)."""
    if not _JOB_ID_RE.fullmatch(job_id or ""):
        raise RuntimeError(f"invalid job_id: {job_id!r}")
    return job_id


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── helpers ───────────────────────────────────────────────────────────────────

def _set_job_status(job_id: str, status: str, **kwargs):
    sets = ["status=?"] + [f"{k}=?" for k in kwargs]
    vals = [status] + list(kwargs.values()) + [job_id]
    with get_db() as db:
        db.execute(f"UPDATE jobs SET {','.join(sets)} WHERE id=?", vals)


def _register_artifact(job_id, direction, atype, filename, rel_path,
                       size_bytes=None, sop_class=None, instance_uid=None):
    with get_db() as db:
        db.execute(
            """INSERT INTO artifacts
               (job_id,direction,artifact_type,filename,rel_path,size_bytes,
                dicom_sop_class,dicom_instance_uid)
               VALUES (?,?,?,?,?,?,?,?)""",
            (job_id, direction, atype, filename, rel_path,
             size_bytes, sop_class, instance_uid),
        )


# ── files of the jobs ─────────────────────────────────────────────────────────

def _remove_images(job_id: str) -> None:
    """Without this, the server keeps a second copy of each analysed image for ever.

    Their list stays in the database: trigger_instance() counts them.
    """
    for image in (Path(JOBS_DATA_DIR) / _validate_job_id(job_id) / "input").glob("*.dcm"):
        image.unlink()


def remove_old_images() -> None:
    """What the versions up to 0.7 kept, and what a power cut left."""
    with get_db() as db:
        ended = db.execute("SELECT id FROM jobs WHERE status IN ('COMPLETED','FAILED')").fetchall()
    for row in ended:
        _remove_images(row["id"])


def remove_files(job_id: str) -> None:
    folder = Path(JOBS_DATA_DIR) / _validate_job_id(job_id)
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():     # a pipeline made a folder of its own, with another account
        log.error("Job %s is deleted, but not all its files: see %s", job_id, folder)


def _make_folders(job_id: str) -> Path:
    """The folder for what the pipeline reads, and another for its result."""
    job_dir = Path(JOBS_DATA_DIR) / job_id
    (job_dir / "input").mkdir(parents=True, exist_ok=True)
    (job_dir / "output").mkdir(exist_ok=True)
    # Each image has its own account, and its root has no privilege here (cap_drop).
    (job_dir / "output").chmod(0o777)
    return job_dir / "input"


# ── core runner ───────────────────────────────────────────────────────────────

def unfinished_jobs() -> list[str]:
    with get_db() as db:
        return [r["id"] for r in db.execute(
            "SELECT id FROM jobs WHERE status IN ('PENDING','RUNNING') ORDER BY created_at, rowid")]


async def resume(job_ids: list[str]) -> None:
    """Run again, one at a time, the jobs that the last stop of this service interrupted."""
    for job_id in job_ids:
        log.warning("Job %s was interrupted, it runs again", job_id)
        await run_job(job_id)


# Orthanc or the hub may be starting too: about 5 minutes.
@with_retry(attempts=7, backoff=5.0, exceptions=(httpx.HTTPError,))
async def _prepare(job_id: str, source_type: str) -> None:
    with get_db() as db:
        db.execute("UPDATE jobs SET status='PENDING' WHERE id=?", (job_id,))
        db.execute("DELETE FROM artifacts WHERE job_id=?", (job_id,))
    if source_type == "imaging":
        await _prepare_input(job_id)
    else:
        await _prepare_clinical_input(job_id)


async def run_job(job_id: str):
    """Entry point – called from background task or bus consumer."""
    loop = asyncio.get_event_loop()

    with get_db() as db:
        row = db.execute(
            "SELECT j.*, p.source_type as pipeline_source_type "
            "FROM jobs j JOIN pipelines p ON p.id=j.pipeline_id WHERE j.id=?",
            (job_id,),
        ).fetchone()
        if not row:
            log.error("run_job called for unknown job %s", job_id)
            return
        job = dict(row)

    source_type = job.get("source_type") or job.get("pipeline_source_type") or "imaging"

    try:
        await _prepare(job_id, source_type)

        async with _free_slots:
            _set_job_status(job_id, "RUNNING", started_at=_now_iso(), container_logs="")
            container_id, logs, exit_code = await loop.run_in_executor(
                None, _run_container_sync, job_id
            )
        if exit_code != 0:
            raise RuntimeError(f"Container exited {exit_code}. Logs:\n{logs[-2000:]}")
        await _process_output(job_id)
        _set_job_status(
            job_id, "COMPLETED",
            finished_at=_now_iso(),
            container_id=container_id,
            container_logs=logs[-4000:],
            hub_notified=0,
        )
        duration = _compute_duration(job_id)   # reads the finished_at just stored
        _set_job_status(job_id, "COMPLETED", duration_ms=duration)
        log.info("Job %s completed in %s ms", job_id, duration)
        await hub.notify_pending()

        if source_type == "imaging":
            await _maybe_auto_saveback(job_id)
    except Exception as exc:
        log.exception("Job %s failed: %s", job_id, exc)
        _set_job_status(job_id, "FAILED", finished_at=_now_iso(), error=str(exc)[:1000])
    # Not in a `finally`: a job that the stop of the service interrupts runs again.
    _remove_images(job_id)


async def _whole_series(series_id: str) -> list[str]:
    """The images of a series, once none has arrived for a minute (StableAge of Orthanc)."""
    while True:
        series = await oc.get_series_metadata(series_id)
        if series.get("IsStable", True):
            return series.get("Instances", [])
        await asyncio.sleep(SERIES_POLL_S)


async def _prepare_input(job_id: str):
    """Imaging pipeline: download DICOM instances from Orthanc."""
    _validate_job_id(job_id)
    with get_db() as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    input_dir = _make_folders(job_id)

    orthanc_series_id = job.get("orthanc_series_id")
    if not orthanc_series_id:
        raise RuntimeError("No orthanc_series_id on job – cannot fetch DICOM files")

    instance_ids: list[str] = []
    # Again after the download: other images may have arrived meanwhile.
    while new := [i for i in await _whole_series(orthanc_series_id) if i not in instance_ids]:
        log.info("Downloading %d instances for job %s", len(new), job_id)
        for iid in new:
            instance_ids.append(iid)
            dcm_bytes = await oc.get_instance_file(iid)
            out_path  = input_dir / f"{len(instance_ids):04d}_{iid[:8]}.dcm"
            out_path.write_bytes(dcm_bytes)
            _register_artifact(
                job_id, "input", "dicom",
                out_path.name, f"{job_id}/input/{out_path.name}",
                size_bytes=len(dcm_bytes),
            )
    if not instance_ids:
        raise RuntimeError(f"Series {orthanc_series_id} has no instances in Orthanc")

    with get_db() as db:
        pipeline = dict(
            db.execute("SELECT * FROM pipelines WHERE id=?", (job["pipeline_id"],)).fetchone()
        )

    input_meta = {
        "job_id":            job_id,
        "pipeline_id":       job["pipeline_id"],
        "source_type":       "imaging",
        "series_uid":        job["series_uid"],
        "study_uid":         job["study_uid"],
        "patient_name":      job.get("patient_name", ""),
        "patient_id":        job.get("patient_id", ""),
        "modality":          job.get("modality", ""),
        "body_part":         job.get("body_part", ""),
        "accession_number":  job.get("accession_number", ""),
        "instance_count":    len(instance_ids),
        "pipeline_config":   json.loads(pipeline.get("config_json") or "{}"),
    }
    (input_dir / "input.json").write_text(json.dumps(input_meta, indent=2))


async def _prepare_clinical_input(job_id: str):
    """
    Clinical pipeline (lab_result, emr_event, …): write a payload-only input.json.

    The event of a laboratory result only says which report: the hub gives its values.
    """
    _validate_job_id(job_id)
    with get_db() as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        pipeline = dict(
            db.execute("SELECT * FROM pipelines WHERE id=?", (job["pipeline_id"],)).fetchone()
        )

    input_dir = _make_folders(job_id)

    source_type = job.get("source_type", "lab_result")
    event_payload = json.loads(job.get("event_payload") or "{}")

    if source_type == "lab_result" and hub.HUB_URL:
        event_payload["lab_result"] = await hub.get_lab_result(
            event_payload.get("oe_id") or job["event_source_id"])

    input_meta = {
        "job_id":            job_id,
        "pipeline_id":       job["pipeline_id"],
        "source_type":       source_type,
        "event_source_id":   job.get("event_source_id", ""),
        "patient_id":        job.get("patient_id", ""),
        "pipeline_config":   json.loads(pipeline.get("config_json") or "{}"),
        "payload":           event_payload,
    }
    payload_str = json.dumps(input_meta, indent=2)
    (input_dir / "input.json").write_text(payload_str)
    _register_artifact(
        job_id, "input", "json_payload",
        "input.json", f"{job_id}/input/input.json",
        size_bytes=len(payload_str),
    )


def _files_of(job_id: str, client: docker.DockerClient) -> dict:
    """The container sees the files of its own job in /data/jobs, and no other (DEF-130).
    Docker can give it a part of a volume since its version 26 (API 1.45)."""
    if version_lt(client.api.api_version, "1.45"):
        log.warning("Job %s can read and change the files of the others: update Docker "
                    "to version 26 or later", job_id)
        return {"volumes": {JOBS_VOLUME: {"bind": "/data/jobs", "mode": "rw"}}}
    return {"mounts": [Mount(f"/data/jobs/{job_id}", JOBS_VOLUME, subpath=job_id)]}


def _run_container_sync(job_id: str) -> tuple[str, str, int]:
    _validate_job_id(job_id)
    with get_db() as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        img = dict(db.execute(
            "SELECT docker_image FROM pipelines WHERE id=?", (job["pipeline_id"],)
        ).fetchone())["docker_image"]

    if img not in POC_ALLOWED_IMAGES:
        raise RuntimeError(
            f"image not in allowlist: {img!r} (set POC_ALLOWED_IMAGES to extend)"
        )

    client = docker.from_env()
    label  = "openhis.job"
    # What an interrupted run of this job left.
    for old in client.containers.list(all=True, filters={"label": f"{label}={job_id}"}):
        old.remove(force=True)
    for old in (Path(JOBS_DATA_DIR) / job_id / "output").glob("*"):
        old.unlink()

    container = client.containers.run(
        image=img,
        environment={"JOB_ID": job_id},
        labels={label: job_id},
        network=POC_NETWORK,
        detach=True,
        remove=False,
        mem_limit=POC_MEM_LIMIT,
        memswap_limit=POC_MEM_LIMIT,
        pids_limit=POC_PIDS_LIMIT,
        nano_cpus=int(POC_CPU_LIMIT * 1e9),
        security_opt=["no-new-privileges"],
        cap_drop=["ALL"],
        **_files_of(job_id, client),
    )
    try:
        result = container.wait(timeout=CONTAINER_TIMEOUT)
        logs   = container.logs(tail=CONTAINER_LOG_TAIL).decode("utf-8", errors="replace")
        return container.id, logs, result["StatusCode"]
    finally:
        try:
            container.remove(force=True)
        except docker.errors.NotFound:
            pass


async def _process_output(job_id: str):
    output_dir  = Path(JOBS_DATA_DIR) / job_id / "output"
    result_file = output_dir / "result.json"
    if not result_file.exists():
        raise RuntimeError("Pipeline did not produce output/result.json")

    result = json.loads(result_file.read_text())
    _register_artifact(
        job_id, "output", "json_report",
        "result.json", f"{job_id}/output/result.json",
        size_bytes=result_file.stat().st_size,
    )

    for dcm_file in sorted(output_dir.glob("*.dcm")):
        import pydicom, io as _io
        try:
            ds  = pydicom.dcmread(_io.BytesIO(dcm_file.read_bytes()))
            sop = str(ds.get("SOPClassUID", ""))
            uid = str(ds.get("SOPInstanceUID", ""))
            atype = _dicom_artifact_type(sop)
        except Exception:
            sop, uid, atype = "", "", "dicom"
        _register_artifact(
            job_id, "output", atype,
            dcm_file.name, f"{job_id}/output/{dcm_file.name}",
            size_bytes=dcm_file.stat().st_size,
            sop_class=sop, instance_uid=uid,
        )

    with get_db() as db:
        pipeline = db.execute(
            "SELECT p.* FROM pipelines p JOIN jobs j ON j.pipeline_id=p.id WHERE j.id=?",
            (job_id,)).fetchone()
    summary = {
        # Kept with the result: the pipeline can get another image later.
        "demonstration":    is_demonstration(pipeline),
        "pipeline_version": pipeline["version"],
        # None = the pipeline did not say: shown as undetermined, never as normal.
        "normal":          _flag(result, "normal"),
        "critical":        _flag(result, "critical"),
        "risk_score":      result.get("risk_score"),
        "findings":        result.get("findings", []),
        "findings_count":  len(result.get("findings", [])),
        "impression":      result.get("impression", ""),
        "follow_up":       result.get("follow_up_recommended", False),
        "output_files":    result.get("output_files", []),
    }
    with get_db() as db:
        db.execute("UPDATE jobs SET result_summary=? WHERE id=?",
                   (json.dumps(summary), job_id))


def _flag(result: dict, key: str) -> bool | None:
    value = result.get(key)
    return value if isinstance(value, bool) else None


def _dicom_artifact_type(sop_class: str) -> str:
    SC  = "1.2.840.10008.5.1.4.1.1.7"
    SEG = "1.2.840.10008.5.1.4.1.1.66.4"
    SR  = "1.2.840.10008.5.1.4.1.1.88"
    if sop_class.startswith(SR): return "structured_report"
    if sop_class == SEG:          return "segmentation"
    if sop_class == SC:           return "secondary_capture"
    return "dicom"


def _compute_duration(job_id: str) -> int | None:
    with get_db() as db:
        row = db.execute(
            "SELECT started_at, finished_at FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
    if not row or not row["started_at"] or not row["finished_at"]:
        return None
    t0 = datetime.fromisoformat(row["started_at"])
    t1 = datetime.fromisoformat(row["finished_at"])
    return int((t1 - t0).total_seconds() * 1000)


async def _maybe_auto_saveback(job_id: str):
    with get_db() as db:
        job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
    rule_id = job.get("rule_id")
    if not rule_id:
        return
    with get_db() as db:
        rule = db.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
    if not rule or not rule["auto_saveback"]:
        return
    types = {"structured_report" if t == "report" else t for t in json.loads(rule["saveback_types"] or "[]")}
    with get_db() as db:
        artifacts = rows_to_list(db.execute(
            "SELECT * FROM artifacts WHERE job_id=? AND direction='output'", (job_id,)
        ).fetchall())

    for art in artifacts:
        if art["filename"].endswith(".dcm") and types & {art["artifact_type"], "all"}:
            try:
                await saveback_artifact(job_id, art["id"], trigger_type="AUTO")
            except Exception as exc:      # the result is good, and can be sent from its page
                log.error("Job %s: %s is not in the PACS: %s", job_id, art["filename"], exc)


async def saveback_artifact(job_id: str, artifact_id: int, trigger_type: str = "MANUAL"):
    """Upload one output artifact to Orthanc and record the event."""
    with get_db() as db:
        pipeline = db.execute("SELECT p.* FROM pipelines p JOIN jobs j ON j.pipeline_id=p.id "
                              "WHERE j.id=?", (job_id,)).fetchone()
        if is_demonstration(pipeline):
            raise ValueError("The findings of a demonstration pipeline are random: not saved to the PACS")
        art = dict(db.execute(
            "SELECT * FROM artifacts WHERE id=? AND job_id=?", (artifact_id, job_id)
        ).fetchone())

    file_path = Path(JOBS_DATA_DIR) / art["rel_path"]
    if not file_path.exists():
        raise FileNotFoundError(f"Artifact file not found: {file_path}")
    if file_path.suffix.lower() != ".dcm":
        raise ValueError("Only DICOM artifacts can be saved back to PACS")

    dicom_bytes = file_path.read_bytes()
    try:
        resp       = await oc.upload_dicom(dicom_bytes)
        orthanc_id = resp.get("ID", "")
        with get_db() as db:
            db.execute("UPDATE artifacts SET orthanc_instance_id=? WHERE id=?",
                       (orthanc_id, artifact_id))
            db.execute(
                "INSERT INTO saveback_events"
                " (job_id,artifact_id,orthanc_instance_id,status,trigger_type,completed_at)"
                " VALUES (?,?,?,'SUCCESS',?,?)",
                (job_id, artifact_id, orthanc_id, trigger_type, _now_iso()),
            )
        log.info("Saveback OK: artifact %s → Orthanc %s", artifact_id, orthanc_id)
        return orthanc_id
    except Exception as exc:
        with get_db() as db:
            db.execute(
                "INSERT INTO saveback_events"
                " (job_id,artifact_id,status,trigger_type,error,completed_at)"
                " VALUES (?,?,'FAILED',?,?,?)",
                (job_id, artifact_id, trigger_type, str(exc)[:500], _now_iso()),
            )
        raise
