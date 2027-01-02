"""
Scenario 3 — DICOM Imaging Workflow

Mirrors SCENARIO 3 in docs/verification_and_validation/v-and-v-scenario.md.

Full imaging pipeline validated end-to-end:

    simulator /api/generate
      → Orthanc (DICOM store)
      → Orthanc webhook → integration-hub (ImagingStudy push to OpenMRS)
      → ai-controller auto-trigger (poc-xray pipeline for CR modality)
      → AI job runs in container, produces Observation
      → ai-controller → hub → OpenMRS (Observation push)

Covers:
  ✅ S3.1 — Orthanc /system reachable (DICOM store is up)
  ✅ S3.2 — ai-controller /api/pipelines lists at least poc-xray
  ✅ S3.3 — simulator /api/generate accepts a CR request, returns instance id
  ✅ S3.4 — Orthanc stores the instance (counts increment)
  ✅ S3.5 — integration-hub audit captures orthanc→hub + hub→omrs flow
  ✅ S3.6 — ai-controller /api/jobs shows a job for the new study
  ✅ S3.7 — AI job completes (status COMPLETED, non-empty result_summary)
  ✅ S3.8 — an imaging order placed in OpenMRS enters the RIS worklist
  ✅ S3.9 — the viewer page finds all its scripts and styles (DEF-062)
  ✅ S3.10 — the viewer and Orthanc Explorer get the scripts that report a failure (DEF-068)
  ✅ S3.11 — the random result of S3.7 stops at the hub (DEF-041)
  ✅ S3.12 — the result of a real pipeline reaches the right patient in OpenMRS (DEF-041)
  ✅ S3.13 — a CT is analysed whole (DEF-096)
  ✅ S3.14 — an exam changed or stopped in OpenMRS is no longer to be done (DEF-108)
  ✅ S3.15 — the report follows its order when the number of the patient changes (DEF-116)
  ✅ S3.16 — the report follows a patient merged in OpenMRS (DEF-123)
  ✅ S3.17 — an X-ray of normal size enters by the address of the site (DEF-136)
"""
import base64
import os
import re
import struct
import subprocess
import time
import uuid
import zlib

import httpx
import pytest

from . import test_s04_sso_rbac as sso
from .conftest import PORTAL, env_secret, new_openmrs_number, new_openmrs_patient

browser = sso.browser

pytestmark = pytest.mark.e2e


class TestS3_DICOMImaging:

    def test_s3_1_orthanc_reachable(self, orthanc):
        r = orthanc.get("/system")
        assert r.status_code == 200
        body = r.json()
        assert "ApiVersion" in body and "Version" in body

    def test_s3_2_pipelines_registered(self, ai_api):
        r = ai_api.get("/pipelines")
        assert r.status_code == 200
        pipelines = r.json()
        ids = {p["id"] for p in pipelines}
        assert "poc-xray" in ids, f"poc-xray missing from pipelines: {ids}"

    def test_s3_3_simulator_generates_cr_study(self, simulator_api, orthanc, request):
        """Ask the simulator to produce one CR chest-PA instance."""
        before = orthanc.get("/statistics").json()["CountInstances"]

        r = simulator_api.post("/generate", json={
            "modality": "CR",
            "patient":  {
                "id":        "E2E-IMG-001",
                "name":      "E2E^Imaging",
                "birthdate": "19800101",
                "sex":       "M",
            },
            "params": {
                "body_part":     "CHEST",
                "view_position": "PA",
            },
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["modality"]       == "CR"
        assert body["body_part"]      == "CHEST"
        assert isinstance(body["instance_ids"], list) and body["instance_ids"]
        request.config.cache.set("s3/instance_ids",    body["instance_ids"])
        request.config.cache.set("s3/before_instances", before)

    def test_s3_4_orthanc_stored_instance(self, orthanc, request):
        before = request.config.cache.get("s3/before_instances", 0)
        # Allow a few hundred ms for the simulator's POST → Orthanc sequence.
        for _ in range(10):
            after = orthanc.get("/statistics").json()["CountInstances"]
            if after > before:
                break
            time.sleep(0.3)
        else:
            pytest.fail(f"Orthanc instance count did not increase from {before}")
        assert after >= before + 1

        # Instance is fetchable
        inst_id = request.config.cache.get("s3/instance_ids", [None])[0]
        assert inst_id
        r = orthanc.get(f"/instances/{inst_id}")
        assert r.status_code == 200

    def test_s3_5_hub_audit_captures_imaging_flow(self, hub_api):
        """
        Within ~5s the integration-hub should log:
            orthanc→hub  ImagingStudy webhook_received
            hub→omrs     ImagingStudy fhir_pushed ok, or not_supported: the
                         OpenMRS of the emr profile has no ImagingStudy resource
        """
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            r = hub_api.get("/audit", params={"limit": 50})
            assert r.status_code == 200
            events = r.json().get("events", [])
            saw_webhook = any(
                e["event_type"] == "webhook_received"
                and e["direction"] == "orthanc→hub"
                and e["resource_type"] == "ImagingStudy"
                for e in events
            )
            saw_push = any(
                e["direction"] == "hub→omrs"
                and e["resource_type"] == "ImagingStudy"
                and e["status"] in ("ok", "not_supported")
                for e in events
            )
            if saw_webhook and saw_push:
                return
            time.sleep(0.5)
        pytest.fail(
            "hub audit did not record orthanc→hub + hub→omrs ImagingStudy flow "
            "within 8s — Orthanc webhook or FHIR push path is broken"
        )

    def test_s3_6_ai_controller_created_job(self, ai_api, orthanc, request):
        """A new AI job appears for the study within ~10s of the Orthanc push."""
        series = orthanc.get(f"/instances/{request.config.cache.get('s3/instance_ids', [None])[0]}").json()["ParentSeries"]
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            r = ai_api.get("/jobs", params={"limit": 20})
            assert r.status_code == 200
            jobs = r.json()
            cr_jobs = [j for j in jobs if j["orthanc_series_id"] == series and j["pipeline_id"] == "poc-xray"]
            if cr_jobs:
                request.config.cache.set("s3/job_id", cr_jobs[0]["id"])
                return
            time.sleep(0.5)
        pytest.fail("ai-controller did not auto-create a poc-xray job within 12s")

    def test_s3_7_ai_job_completes(self, ai_api, request):
        """The poc-xray job reaches COMPLETED with a non-empty result_summary. It first
        waits for a minute without a new image in the series."""
        job_id = request.config.cache.get("s3/job_id", None)
        assert job_id

        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            r = ai_api.get(f"/jobs/{job_id}")
            assert r.status_code == 200
            job = r.json()
            if job["status"] == "COMPLETED":
                assert job["result_summary"], "result_summary empty for completed job"
                return
            if job["status"] in ("FAILED", "ERROR"):
                pytest.fail(f"poc-xray job ended in {job['status']}: {job.get('error')}")
            time.sleep(0.5)
        pytest.fail(f"AI job {job_id} did not complete within 90s")

    def test_s3_8_openmrs_imaging_order_reaches_the_worklist(
            self, hub_api, ris_api, openmrs_patient, place_openmrs_order):
        """DEF-051: OpenMRS → hub → bus → RIS, within a poll cycle."""
        chest_xray = "12AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        placed = place_openmrs_order(chest_xray, urgency="STAT", clinicalHistory="E2E cough")

        def in_ris() -> list[dict]:
            r = ris_api.get("/orders", params={"mrn": openmrs_patient["mrn"]})
            assert r.status_code == 200, r.text
            return r.json()

        deadline = time.monotonic() + 90
        while not (found := in_ris()) and time.monotonic() < deadline:
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
        assert [o["openmrs_order_id"] for o in found] == [placed]
        [order] = found
        assert (order["status"], order["priority"], order["clinical_info"]) == (
            "PENDING", "STAT", "E2E cough")
        assert order["exam"]
        # OpenMRS does not know them: the RIS must not make them up.
        assert (order["modality"], order["body_part"], order["accession_number"]) == (
            "", None, None)

        hub_api.post("/atomfeed/trigger")
        time.sleep(5)
        assert len(in_ris()) == 1

    def test_s3_9_viewer_finds_its_files(self, http):
        page = http.get("/ohif/")
        assert page.status_code == 200
        html = re.sub(r"<!--.*?-->", "", page.text, flags=re.S)
        files = re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css))"', html)
        assert len(files) > 3, files
        answers = {f: http.get(f) for f in files}
        wrong = {f: (r.status_code, r.headers.get("content-type")) for f, r in answers.items()
                 if r.status_code != 200 or "html" in r.headers.get("content-type", "")}
        assert not wrong

    def test_s3_10_viewers_report_their_failures(self, http, orthanc):
        """What the scripts do is in tests/unit/platform/test_page_session.py."""
        assert "/session.js" in http.get("/app-config.js").text
        assert "/orthanc-errors.js" in orthanc.get("/app/explorer.html").text
        for script in ("/session.js", "/orthanc-errors.js"):
            r = http.get(script)
            assert r.status_code == 200 and "javascript" in r.headers["content-type"], script

    def test_s3_11_a_random_result_stops_at_the_hub(self, hub_api, request):
        job_id = request.config.cache.get("s3/job_id", None)
        assert job_id
        [row] = _hub_rows(hub_api, job_id)
        assert row["status"] == "not_supported" and "random" in row["detail"]

    def test_s3_12_a_real_result_reaches_openmrs(
            self, ai_api, hub_api, admin_api, simulator_api, orthanc, openmrs_patient,
            docker_available):
        """A pipeline of the site, with a fixed result. It sends nothing to OpenMRS
        until the administrator switches it on. The demonstration pipeline runs on the
        same images: its result must not be there. DEF-126: its finding says whether it can
        call the services, where the images of all the patients are."""
        image = "openhis-e2e/ai:latest"
        if image not in env_secret("POC_ALLOWED_IMAGES", "") or not docker_available:
            pytest.skip(f"add {image} to POC_ALLOWED_IMAGES in .env to run this step")
        subprocess.run(["docker", "build", "-q", "-t", image, "-"], input=REAL_PIPELINE,
                       text=True, check=True, capture_output=True, timeout=60)
        ai_api.post("/pipelines", json={
            "id": "e2e-ai", "name": "E2E chest", "version": "2.1", "docker_image": image})

        made = simulator_api.post("/generate", json={
            "modality": "CR", "params": {"body_part": "CHEST", "view_position": "PA"},
            "patient": {"patient_id": openmrs_patient["mrn"], "patient_name": "Probe^Endtoend",
                        "dob": "1985-05-05", "sex": "F"}})
        assert made.status_code == 200, made.text
        series = orthanc.get(f"/instances/{made.json()['instance_ids'][0]}").json()["ParentSeries"]

        def run() -> str:
            started = ai_api.post("/jobs", json={"pipeline_id": "e2e-ai", "orthanc_series_id": series})
            assert started.status_code == 202, started.text
            job_id, deadline = started.json()["job_id"], time.monotonic() + 90
            while (job := ai_api.get(f"/jobs/{job_id}").json())["status"] != "COMPLETED":
                assert job["status"] != "FAILED" and time.monotonic() < deadline, job["error"]
                time.sleep(0.5)
            return job_id

        def in_openmrs() -> list[dict]:
            r = httpx.get(f"{PORTAL}/openmrs/ws/fhir2/R4/Observation", timeout=30,
                          params={"patient": openmrs_patient["uuid"]},
                          headers=openmrs_patient["headers"])
            assert r.status_code == 200, r.text[:200]
            return [e["resource"] for e in r.json().get("entry", [])]

        assert ai_api.patch("/pipelines/poc-xray", json={"to_openmrs": 1}).status_code == 422
        ai_api.patch("/pipelines/e2e-ai", json={"to_openmrs": 0})
        kept, deadline = run(), time.monotonic() + 30
        while kept not in admin_api.get("/events/recent", params={"limit": 50}).text:
            assert time.monotonic() < deadline, "no ai.result.ready on the bus"
            time.sleep(0.5)
        ai_api.patch("/pipelines/e2e-ai", json={"to_openmrs": 1})
        try:
            job_id = run()
            [row] = _hub_rows(hub_api, job_id)
        finally:
            ai_api.patch("/pipelines/e2e-ai", json={"to_openmrs": 0})
        assert (row["direction"], row["status"]) == ("hub→omrs", "ok"), row
        [filed] = in_openmrs()
        assert filed["status"] == "preliminary"
        assert filed["valueString"].startswith("AI RESULT - NOT REVIEWED BY A RADIOLOGIST\n")
        assert "E2E chest 2.1" in filed["valueString"]
        assert filed["valueString"].endswith("\nNothing to report.\n- E2E finding (left)")

    def test_s3_13_a_ct_is_analysed_whole(self, ai_api, simulator_api, orthanc):
        """DEF-096: the analysis started with the first image, without the next ones."""
        made = simulator_api.post("/generate", timeout=60, json={
            "modality": "CT", "patient": {},
            "params": {"body_part": "CHEST", "slice_count": 40, "rows": 64, "cols": 64}})
        assert made.status_code == 200, made.text
        series = orthanc.get(f"/instances/{made.json()['instance_ids'][-1]}").json()["ParentSeries"]
        assert len(orthanc.get(f"/series/{series}").json()["Instances"]) == 40

        def analyses() -> list[dict]:
            return [j for j in ai_api.get("/jobs", params={"limit": 50}).json()
                    if j["orthanc_series_id"] == series]

        deadline = time.monotonic() + 100
        while [j["status"] for j in analyses()] != ["COMPLETED"]:
            assert time.monotonic() < deadline, analyses()
            time.sleep(1)
        files = ai_api.get(f"/artifacts/job/{analyses()[0]['id']}").json()
        assert len([f for f in files if f["direction"] == "input"]) == 40

    def test_s3_14_an_exam_that_is_changed_or_stopped(
            self, hub_api, ris_api, openmrs_patient, place_openmrs_order):
        """DEF-108: only the exams still to be done are to be done."""
        chest_xray = "12AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"

        def wait_for(expected: dict[str, tuple[str, str]]) -> None:
            deadline = time.monotonic() + 90
            while True:
                r = ris_api.get("/orders", params={"mrn": openmrs_patient["mrn"]})
                assert r.status_code == 200, r.text
                seen = {o["openmrs_order_id"]: (o["priority"], o["status"]) for o in r.json()}
                if seen == expected:
                    return
                assert time.monotonic() < deadline, f"{seen} instead of {expected}"
                hub_api.post("/atomfeed/trigger")
                time.sleep(5)

        first = place_openmrs_order(chest_xray)
        wait_for({first: ("ROUTINE", "PENDING")})
        urgent = place_openmrs_order(chest_xray, action="REVISE", previousOrder=first, urgency="STAT")
        wait_for({first: ("ROUTINE", "CANCELLED"), urgent: ("STAT", "PENDING")})
        place_openmrs_order(chest_xray, action="DISCONTINUE", previousOrder=urgent)
        wait_for({first: ("ROUTINE", "CANCELLED"), urgent: ("STAT", "CANCELLED")})

    def test_s3_15_the_number_of_the_patient_changes_before_the_report(
            self, hub_api, ris_api, openmrs_patient, place_openmrs_order):
        """DEF-116: the number was a mistake, and is given to another patient.
        DEF-120: the clinician reads the recommendation too."""
        exam = self._exam(hub_api, ris_api, openmrs_patient, place_openmrs_order)
        rest = {"headers": {**openmrs_patient["headers"], "Content-Type": "application/json"}, "timeout": 30}
        numbers = f"{PORTAL}/openmrs/ws/rest/v1/patient/{openmrs_patient['uuid']}/identifier"
        [number] = httpx.get(numbers, **rest).json()["results"]
        r = httpx.post(f"{numbers}/{number['uuid']}", json={"identifier": new_openmrs_number()}, **rest)
        assert r.status_code == 200, r.text[:300]
        other = new_openmrs_patient(openmrs_patient["mrn"])

        self._report(ris_api, exam, recommendation="Biopsy.")
        assert self._read(openmrs_patient) == ["Nodule.\n\n--- RECOMMENDATION ---\nBiopsy."]
        assert self._read(other, wait=0) == []
        r = hub_api.get(f"/context/patients/{other['uuid']}/imaging")     # for the patient portal
        assert (r.status_code, r.json()) == (200, [])

    def test_s3_16_the_patient_is_merged_after_the_report(
            self, hub_api, ris_api, openmrs_patient, place_openmrs_order, browser):
        """DEF-123: OpenMRS leaves the report in the record that is gone."""
        self._report(ris_api, self._exam(hub_api, ris_api, openmrs_patient, place_openmrs_order))
        assert self._read(openmrs_patient) == ["Nodule."]
        kept = new_openmrs_patient()
        sso.merge_in_openmrs(browser, kept, openmrs_patient)
        hub_api.post("/atomfeed/trigger")
        assert self._read(kept) == ["Nodule."]

    def test_s3_17_an_image_of_normal_size_enters(self, orthanc):
        """DEF-136: nginx refused everything above 1 MB. Orthanc Explorer sends the files in this way."""
        def part(name: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

        side = 1400
        noise = b"".join(b"\0" + os.urandom(side) for _ in range(side))
        png = (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0))
               + part(b"IDAT", zlib.compress(noise, 1)) + part(b"IEND", b""))
        made = orthanc.post("/tools/create-dicom", timeout=60, json={
            "Tags": {"PatientID": f"E2E-{uuid.uuid4().hex[:8]}", "PatientName": "E2E^SIZE", "Modality": "OT"},
            "Content": "data:image/png;base64," + base64.b64encode(png).decode()})
        assert made.status_code == 200, f"{made.status_code}: {made.text[:200]}"
        instance = f"/instances/{made.json()['ID']}"
        try:
            image = orthanc.get(f"{instance}/file", timeout=60).content
            assert len(image) > side * side
            sent = orthanc.post("/instances", content=image, timeout=60)
            assert sent.status_code == 200 and sent.json()["ID"] == made.json()["ID"], sent.text[:200]
        finally:
            orthanc.delete(instance)

    @staticmethod
    def _exam(hub_api, ris_api, patient: dict, place_order) -> int:
        """Order a chest X-ray in OpenMRS. Returns its id in the RIS, once it is there."""
        placed, deadline = place_order("12AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"), time.monotonic() + 90
        while not (found := ris_api.get("/orders", params={"mrn": patient["mrn"]}).json()):
            assert time.monotonic() < deadline, "no order in the RIS"
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
        assert [o["openmrs_order_id"] for o in found] == [placed]
        return found[0]["id"]

    @staticmethod
    def _report(ris_api, exam: int, **fields) -> None:
        r = ris_api.post("/reports", json={
            "order_id": exam, "impression": "Nodule.", "status": "FINAL", **fields})
        assert r.status_code == 201, r.text

    @staticmethod
    def _read(patient: dict, wait: int = 60) -> list[str]:
        """The imaging reports of a patient in OpenMRS, as soon as there is one."""
        deadline = time.monotonic() + wait
        while True:
            r = httpx.get(f"{PORTAL}/openmrs/ws/fhir2/R4/DiagnosticReport", timeout=30,
                          params={"patient": patient["uuid"]}, headers=patient["headers"])
            assert r.status_code == 200, r.text[:200]
            found = [e["resource"]["conclusion"] for e in r.json().get("entry", [])]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(2)


REAL_PIPELINE = r"""
FROM openhis/poc-xray:latest
CMD ["python", "-c", "import json, os, socket\ntry:\n    socket.create_connection(('orthanc', 8042), 3)\n    seen = 'calls Orthanc'\nexcept OSError:\n    seen = 'E2E finding'\nif os.listdir('/data/jobs') != [os.environ[\"JOB_ID\"]]:\n    seen = 'sees the other analyses'\njson.dump({'normal': True, 'critical': False, 'impression': 'Nothing to report.', 'findings': [{'description': seen, 'location': 'left'}]}, open(f'/data/jobs/{os.environ[\"JOB_ID\"]}/output/result.json', 'w'))"]
"""


def _hub_rows(hub_api, job_id: str) -> list[dict]:
    """What the hub wrote about an AI job, as soon as there is something."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        events = hub_api.get("/audit", params={"limit": 200}).json()["events"]
        if rows := [e for e in events if e["resource_id"] == job_id]:
            return rows
        time.sleep(1)
    pytest.fail(f"the hub audit says nothing about the AI job {job_id}")
