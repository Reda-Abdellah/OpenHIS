"""
Scenario 6 — Resilience & Recovery: S6.4, the power cut.

While patients, orders, results and images come in, every container is killed at
once, then started at once, in any order, as after a power cut. Whatever a system
accepted before the cut must be in every system it is meant for, once.
"""
import os
import random
import string
import subprocess
import threading
import time

import httpx
import pytest

from . import conftest as stack

pytestmark = [pytest.mark.e2e, pytest.mark.resilience]

HAEMOGLOBIN = "21AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"     # LOINC 718-7


def _docker(*args: str, check: bool = True) -> list[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120,
                          check=check).stdout.split()


def _containers(*filters: str) -> list[str]:
    options = [part for f in filters for part in ("--filter", f)]
    return _docker("ps", "-q", "--filter", "label=com.docker.compose.project=openhis", *options)


class _Work:
    """People and machines who go on until the power is cut. Keeps what was accepted."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.ordered: list[dict] = []       # OpenMRS patients with their order
        self.results: list[tuple] = []      # (OpenMRS patient, haemoglobin received by HL7)
        self.registered: list[tuple] = []   # (MPI id, family name)
        self.images: list[str] = []         # Orthanc instances
        self.failures: list[Exception] = []
        self._cut = threading.Event()
        self._threads = [threading.Thread(target=self._repeat, args=(step,)) for step in (
            self._order, self._register, self._image, self._synchronise)]

    def _repeat(self, make) -> None:
        with stack._client("", self.token) as http:
            while not self._cut.is_set():
                try:
                    make(http)
                except (httpx.HTTPError, AssertionError) as error:
                    if not self._cut.is_set():
                        self.failures.append(error)
                        return

    def _order(self, http) -> None:
        patient = stack.new_openmrs_patient()
        patient["order"] = stack.openmrs_orders(patient)(HAEMOGLOBIN, urgency="STAT")
        self.ordered.append(patient)
        value = round(random.uniform(7, 17), 1)
        stamp = time.strftime("%Y%m%d%H%M%S+0000", time.gmtime())
        r = http.post("/hl7/api/messages/inbound", json={"raw": "\r".join([
            rf"MSH|^~\&|E2ELAB|LAB|OPENHIS|HOSP|{stamp}||ORU^R01|E2E-{time.time_ns()}|P|2.5",
            f"PID|1||{patient['mrn']}^^^HOSP^MR||Probe^Endtoend||19850305|F",
            f"OBR|1|E2E-ORD|E2E-FIL|58410-2^CBC panel^LN|||{stamp}",
            f"OBX|1|NM|718-7^Haemoglobin^LN||{value}|g/dL|12.0-16.0||||F|||{stamp}"])})
        assert r.status_code == 202 and r.json()["status"] == "accepted", r.text
        self.results.append((patient, value))
        time.sleep(0.5)

    def _register(self, http) -> None:
        family = "Cut" + "".join(random.choices(string.ascii_lowercase, k=10))
        r = http.post("/mpi/api/patients", json={
            "mrn": f"E2E-{family}", "firstname": "Power", "lastname": family,
            "birthdate": "1990-02-01", "sex": "female"})
        assert r.status_code == 201, r.text
        self.registered.append((r.json()["id"], family))
        time.sleep(0.5)

    def _image(self, http) -> None:
        r = http.post("/simulator/api/generate", json={
            "modality": "CR", "params": {"body_part": "CHEST", "view_position": "PA"}, "patient": {}})
        assert r.status_code == 200, r.text
        self.images += r.json()["instance_ids"]
        time.sleep(2)

    def _synchronise(self, http) -> None:
        http.post("/integration-hub/api/atomfeed/trigger")
        time.sleep(1)

    def until_the_cut(self, seconds: float) -> None:
        for thread in self._threads:
            thread.start()
        time.sleep(seconds)
        self._cut.set()
        _docker("kill", *_containers(), check=False)        # an AI pipeline may have just ended
        for thread in self._threads:
            thread.join(timeout=120)


def _power_is_back(timeout: float = 600) -> None:
    """Docker starts the containers of a computer that starts all at once: no order."""
    stopped = _docker("ps", "-aq", "--filter", "label=com.docker.compose.project=openhis")
    policies = _docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", *stopped)
    _docker("start", *(c for c, policy in zip(stopped, policies) if policy != "no"))
    deadline = time.monotonic() + timeout
    while waiting := _containers("health=starting") + _containers("health=unhealthy"):
        assert time.monotonic() < deadline, _docker("inspect", "-f", "{{.Name}}", *waiting)
        time.sleep(3)


def test_s6_4_nothing_accepted_is_lost_in_a_power_cut(
        admin_token, docker_available, stack_secret, openelis_orders, openelis_pages):
    if os.environ.get("POWER_CUT") != "1" or not docker_available:
        pytest.skip("set POWER_CUT=1 to kill every container of this stack (needs docker)")
    for path in ("/openmrs/", "/OpenELIS-Global/", "/orthanc/system"):
        stack.needs_route(path)

    openelis_pages = openelis_pages[0]
    work = _Work(admin_token)
    work.until_the_cut(seconds=15)
    print(f"accepted: {len(work.ordered)} orders, {len(work.results)} results, "
          f"{len(work.registered)} patients of the MPI, {len(work.images)} images")
    started = time.monotonic()
    _power_is_back()
    print(f"healthy after {time.monotonic() - started:.0f} s")
    assert not work.failures, work.failures
    assert work.ordered and work.results and work.registered and work.images

    openelis = httpx.Client(
        base_url=stack.PORTAL, timeout=30,
        auth=(stack_secret("OPENELIS_USER", "admin"),
              stack_secret("OPENELIS_PASSWORD", "adminADMIN!")))
    openmrs = httpx.Client(base_url=f"{stack.PORTAL}/openmrs/ws/fhir2/R4", timeout=30,
                           headers=stack.new_openmrs_patient()["headers"])

    with stack._client("", admin_token) as http:
        series = []
        for instance in work.images:
            r = http.get(f"/orthanc/instances/{instance}")
            assert r.status_code == 200, instance
            series.append(r.json()["ParentSeries"])

        def entries(client, url: str, **params) -> list[dict]:
            r = client.get(url, params=params)
            assert r.status_code == 200, f"{url}: {r.status_code} {r.text[:200]}"
            return [e["resource"] for e in r.json().get("entry", [])]

        def missing() -> list[str]:
            wrong = []
            for patient in work.ordered:
                known = len(entries(http, "/mpi/fhir/Patient", identifier=patient["mrn"]))
                order = len(openelis_orders(patient["order"]))
                if (known, order) != (1, 1):
                    wrong.append(f"order {patient['order']}: {known} in the MPI, {order} in OpenELIS")
            for patient, value in work.results:
                values = [o["valueQuantity"]["value"] for o in entries(
                    openmrs, "/Observation", patient=patient["uuid"])]
                if values != [value]:
                    wrong.append(f"result {value} of {patient['uuid']}: {values}")
            for master_id, family in work.registered:
                saved = http.get(f"/mpi/api/patients/{master_id}").status_code
                sent = len(entries(openelis, "/OpenELIS-Global/fhir/Patient", family=family))
                shown = len(openelis_pages("rest/patient-search-results", lastName=family
                                           ).json()["patientSearchResults"])
                if (saved, sent, shown) != (200, 1, 1):
                    wrong.append(f"patient {family}: MPI {saved}, {sent} in the FHIR store of "
                                 f"OpenELIS, {shown} on its pages")
            jobs = http.get("/ai-controller/api/jobs", params={"limit": 1000}).json()
            for image in series:
                analyses = [j["status"] for j in jobs if j["orthanc_series_id"] == image]
                if analyses != ["COMPLETED"]:
                    wrong.append(f"image {image}: analyses {analyses}")
            return wrong

        deadline = time.monotonic() + 420        # OpenELIS looks for new orders every 2 min
        while wrong := missing():
            print(f"after {time.monotonic() - started:.0f} s, {len(wrong)} missing: {wrong[0]}")
            assert time.monotonic() < deadline, "\n".join(wrong)
            http.post("/integration-hub/api/atomfeed/trigger")
            time.sleep(10)
    print(f"everything in place after {time.monotonic() - started:.0f} s")
