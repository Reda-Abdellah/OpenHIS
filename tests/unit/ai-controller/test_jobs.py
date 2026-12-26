def test_list_jobs_empty(client):
    r = client.get("/api/jobs")
    assert r.status_code == 200
    assert isinstance(r.json(), list)

def test_list_jobs_with_filter(client):
    r = client.get("/api/jobs?status=completed")
    assert r.status_code == 200

def test_manual_trigger_orthanc_unreachable(client):
    """Trigger should fail gracefully when Orthanc is not available."""
    # poc-xray is seeded by init_db; no need to create it
    r = client.post("/api/jobs", json={
        "pipeline_id": "poc-xray",
        "orthanc_series_id": "FAKE-SERIES-ID",
        "trigger_type": "MANUAL"
    })
    # Expect either 503 (Orthanc unreachable) or 202 (queued)
    assert r.status_code in (202, 503)

def test_job_stats_hold_numbers_only(client):
    assert client.get("/api/jobs/stats").json() == {
        "total": 0, "by_status": {}, "avg_duration_ms": None}
    from database import get_db
    with get_db() as db:
        for i, (status, duration) in enumerate(
                [("COMPLETED", 1000), ("COMPLETED", 2000), ("FAILED", None), ("RUNNING", None)]):
            db.execute("INSERT INTO jobs (id, pipeline_id, status, duration_ms) VALUES (?,?,?,?)",
                       (f"job-{i}", "poc-xray", status, duration))
    assert client.get("/api/jobs/stats").json() == {
        "total": 4, "by_status": {"COMPLETED": 2, "FAILED": 1, "RUNNING": 1},
        "avg_duration_ms": 1500}
