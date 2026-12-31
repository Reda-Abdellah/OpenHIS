"""DEF-017 — a finalised radiology report reaches OpenMRS under the right
patient, with its text, once; or it is recorded as failed.

OpenMRS is played by a small stand-in with the rules of its fhir2 module: a
POST ignores the client's id, a PUT on an unknown id is a 404, a report needs a
concept OpenMRS knows, its conclusion is limited to 1024 characters and its
presentedForm is not kept (DEF-044).
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

EVENT = {"report_id": 7, "order_id": 42}
RADIOLOGY_RESULTS = "1392AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"     # CIEL, datatype Text


class Openmrs:
    def __init__(self, router):
        self.patients = {"MRN-1": ["pat-uuid-1"]}
        self.identity: dict = {}
        self.orders = {"ORDER-1": "pat-uuid-1"}     # and who they are for
        self.reports: dict[str, dict] = {}
        self.texts: dict[str, dict] = {}
        self.gone: dict[str, dict] = {}     # what the REST API still says of a voided text
        self.refuse: int | None = None
        self.lose_answer = False
        self.posts = 0
        router.route(host="openmrs-hub-test").mock(side_effect=self.answer)

    def answer(self, req):
        *_, last = parts = req.url.path.split("/")
        if req.method == "GET" and last == "Patient":
            found = self.patients.get(req.url.params["identifier"], [])
            return self._bundle({"resourceType": "Patient", "id": i, **self.identity} for i in found)
        if req.method == "GET" and parts[-2] == "obs":
            return httpx.Response(200, json=self.gone[last]) if last in self.gone \
                else httpx.Response(200 if last in self.texts else 404, json={"voided": False, "auditInfo": {}})
        if req.method == "GET" and parts[-2] == "ServiceRequest":
            if last not in self.orders:
                return httpx.Response(410)
            return httpx.Response(200, json={
                "id": last, "subject": {"reference": f"Patient/{self.orders[last]}"}})
        if req.method == "GET" and last == "Observation":
            wanted = (f"Patient/{req.url.params['patient']}", req.url.params["date"])
            return self._bundle({**t, "id": i} for i, t in self.texts.items()
                                if (t["subject"]["reference"], t["effectiveDateTime"]) == wanted)
        if req.method == "GET" and last == "DiagnosticReport":
            wanted = (req.url.params["patient"], req.url.params["issued"])
            return self._bundle(
                r for r in self.reports.values()
                if (r["subject"]["reference"].split("/")[1], r["issued"]) == wanted)
        if self.refuse:
            return httpx.Response(self.refuse)
        if req.method == "DELETE":
            return httpx.Response(200 if self.texts.pop(last, None) else 404)
        body = json.loads(req.content)
        if body["code"].get("coding") != [{"code": RADIOLOGY_RESULTS}]:
            return httpx.Response(422)
        if last == "Observation":
            text_id = f"text-{len(self.texts) + 1}-{self.posts}"
            self.texts[text_id] = body
            return httpx.Response(201, json={"id": text_id})
        if len(body["conclusion"] or "") > 1024:
            return httpx.Response(500)
        if req.method == "PUT":
            if last not in self.reports:
                return httpx.Response(404)
            assert body["id"] == last, "fhir2 refuses a body whose id differs"
        else:
            assert parts[-1] == "DiagnosticReport"
            self.posts += 1
            last = f"omrs-{self.posts}"
        self.reports[last] = {**body, "id": last}
        if self.lose_answer:
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(200 if req.method == "PUT" else 201, json=self.reports[last])

    @staticmethod
    def _bundle(resources):
        return httpx.Response(200, json={"entry": [{"resource": r} for r in resources]})


class Ris:
    """GET /api/reports/order/42 with real authentication."""

    def __init__(self, router):
        self.report = {
            "id": 7, "order_id": 42, "status": "FINAL", "modality": "CT", "mrn": "MRN-1",
            "patient_name": "Test, Patient", "radiologist": "r.test",
            "findings": "8 mm nodule.", "impression": "Pulmonary nodule.",
            "finalized_at": "2026-12-25 10:00:00", "updated_at": "2026-12-25 10:00:00"}
        router.route(host="ris").mock(side_effect=self.answer)

    def answer(self, req):
        if req.headers.get("authorization") != "Bearer hub-token":
            return httpx.Response(401)
        if req.url.path != "/api/reports/order/42":
            return httpx.Response(404)
        return httpx.Response(200, json=self.report)


@pytest.fixture
def ris(world, keycloak):
    return Ris(keycloak)


@pytest.fixture
def openmrs(world, keycloak):
    return Openmrs(keycloak)


@pytest.fixture
def hub(ris, openmrs, start):
    return start()


def send(hub, event=EVENT):
    """POST the event as the RIS does, background work included."""
    from fastapi.testclient import TestClient
    r = TestClient(hub.main.app).post("/api/events/report-final", json=event)
    assert r.json() == {"status": "queued"}


def retry(hub, world):
    world.now += 600
    hub.run(hub.worker.delivery.drain)


def test_report_reaches_the_right_patient_with_its_text(hub, openmrs):
    send(hub)
    (report,) = openmrs.reports.values()
    assert report["subject"] == {"reference": "Patient/pat-uuid-1"}
    assert report["conclusion"] == "Pulmonary nodule."
    assert base64.b64decode(report["presentedForm"][0]["data"]) == b"8 mm nodule."
    assert report["status"] == "final"
    assert report["issued"] == "2026-12-25T10:00:00Z"
    assert report["identifier"] == [{"system": "urn:openhis:ris-report", "value": "7"}]
    assert hub.rows(event_type="fhir_pushed", status="ok", resource_id="42")
    assert hub.published == [
        ("radiology.report.ready", {"order_id": 42, "patient_id": "pat-uuid-1"})]


@pytest.mark.parametrize("mrn", ["MRN-UNKNOWN", "", None])
def test_report_of_an_unknown_patient_is_never_filed(hub, openmrs, ris, world, mrn):
    ris.report["mrn"] = mrn
    send(hub)
    assert openmrs.reports == {}
    assert hub.rows(status="ok", event_type="fhir_pushed") == []
    (row,) = hub.rows(event_type="fhir_push_failed", resource_id="42")
    assert row["status"] == "failed" and "patient" in row["detail"]
    assert "MRN-UNKNOWN" not in row["detail"]

    # Registered in OpenMRS in the meantime: the retry files it.
    ris.report["mrn"] = "MRN-1"
    retry(hub, world)
    assert len(openmrs.reports) == 1


def test_mrn_shared_by_two_patients_is_not_guessed(hub, openmrs):
    openmrs.patients["MRN-1"] = ["pat-uuid-1", "pat-uuid-2"]
    send(hub)
    assert openmrs.reports == {}
    assert hub.rows(event_type="fhir_push_failed", resource_id="42")


@pytest.mark.parametrize("status", [401, 422, 500])
def test_refused_report_is_audited_as_failed_then_retried(hub, openmrs, world, status):
    openmrs.refuse = status
    send(hub)
    assert hub.rows(event_type="fhir_pushed") == []
    (row,) = hub.rows(event_type="fhir_push_failed", resource_id="42")
    assert f"HTTP {status}" in row["detail"]
    assert hub.published == []

    openmrs.refuse = None
    retry(hub, world)
    assert len(openmrs.reports) == 1
    assert hub.topics() == ["radiology.report.ready"]


def test_addendum_updates_the_same_report(hub, openmrs, ris, start):
    send(hub)
    ris.report.update(status="ADDENDUM", impression="Pulmonary nodule.\n\n--- ADDENDUM ---\nLeft.")
    send(start())   # the link to the OpenMRS report survives a restart
    (report,) = openmrs.reports.values()
    assert report["conclusion"].endswith("Left.")
    # "appended" is not in OpenMRS's list and would come back as "unknown".
    assert report["status"] == "amended"


def test_repeated_event_does_not_duplicate_the_report(hub, openmrs):
    for _ in range(3):
        send(hub)
    assert len(openmrs.reports) == 1


def test_simultaneous_events_do_not_duplicate_the_report(hub, openmrs):
    import asyncio

    async def both():
        await asyncio.gather(*[hub.events._handle_report_final(EVENT) for _ in range(3)])
    hub.run(both)
    assert openmrs.posts == 1


def test_lost_answer_does_not_duplicate_the_report(hub, openmrs, world):
    openmrs.lose_answer = True
    send(hub)
    assert hub.rows(event_type="fhir_push_failed", resource_id="42")
    openmrs.lose_answer = False
    retry(hub, world)
    assert openmrs.posts == 1
    assert hub.rows(event_type="retry_ok", resource_id="42")


def test_another_report_is_not_overwritten(hub, openmrs):
    """Same patient, same second: only an identical text can be our own."""
    openmrs.reports["lab-1"] = {
        "id": "lab-1", "subject": {"reference": "Patient/pat-uuid-1"},
        "issued": "2026-12-25T10:00:00Z", "conclusion": "Haemoglobin low."}
    send(hub)
    assert openmrs.reports["lab-1"]["conclusion"] == "Haemoglobin low."
    assert len(openmrs.reports) == 2


def test_identical_report_of_another_order_is_not_overwritten(hub, openmrs, ris):
    """Two "Normal" reports signed in the same second are still two reports."""
    send(hub)
    ris.report["id"] = 8
    send(hub)
    assert {r["identifier"][0]["value"] for r in openmrs.reports.values()} == {"7", "8"}


def test_report_without_finalisation_date_uses_its_creation_date(hub, openmrs, ris):
    """The RIS used to leave finalized_at empty on a report created FINAL."""
    ris.report.update(finalized_at=None, created_at="2026-12-24 09:00:00", status="ADDENDUM")
    send(hub)
    (report,) = openmrs.reports.values()
    assert report["issued"] == "2026-12-24T09:00:00Z"


def test_report_removed_from_openmrs_is_created_again(hub, openmrs):
    send(hub)
    openmrs.reports.clear()
    send(hub)
    assert list(openmrs.reports) == ["omrs-2"]


def test_report_that_is_not_final_is_not_sent(hub, openmrs, ris):
    ris.report["status"] = "DRAFT"
    send(hub)
    assert openmrs.reports == {}
    assert hub.rows(event_type="fhir_push_failed", resource_id="42")


def test_text_in_the_event_does_not_replace_the_ris(hub, openmrs):
    """V&V S2.3 sends an impression and no patient; only the RIS knows whose it is."""
    send(hub, {"report_id": 99001, "order_id": 42001, "impression": "E2E test", "status": "FINAL"})
    assert openmrs.reports == {}
    assert hub.rows(resource_type="DiagnosticReport", resource_id="42001", status="failed")


# ── long reports ────────────────────────────────────────────────────────────

LONG = "Lésion segment VI. " * 60 + "No malignancy."


def linked_text(openmrs, report):
    (link,) = report["result"]
    return openmrs.texts[link["reference"].removeprefix("Observation/")]


def test_long_impression_stays_readable_in_openmrs(hub, openmrs, ris):
    ris.report["impression"] = LONG
    send(hub)
    (report,) = openmrs.reports.values()
    assert len(report["conclusion"]) == 1024
    assert report["conclusion"].startswith("[SHORTENED")
    assert "Lésion segment VI." in report["conclusion"]
    text = linked_text(openmrs, report)
    assert text["valueString"] == LONG
    assert text["subject"] == report["subject"]
    assert (text["status"], text["effectiveDateTime"]) == ("final", report["issued"])


def test_impression_that_fits_is_sent_as_it_is(hub, openmrs, ris):
    ris.report["impression"] = "x" * 1024
    send(hub)
    (report,) = openmrs.reports.values()
    assert report["conclusion"] == "x" * 1024
    assert openmrs.texts == {} and "result" not in report


def test_addendum_to_a_long_report_leaves_one_text(hub, openmrs, ris, start):
    """The superseded text must not stay in the record next to the new one."""
    ris.report["impression"] = LONG
    send(hub)
    ris.report.update(status="ADDENDUM", impression=LONG + "\n\n--- ADDENDUM ---\nLeft.")
    send(start())
    (report,) = openmrs.reports.values()
    (text,) = openmrs.texts.values()
    assert text == linked_text(openmrs, report)
    assert text["valueString"].endswith("Left.")
    assert text["status"] == "amended"


def test_addendum_to_a_long_report_after_a_merge_leaves_one_text(hub, openmrs, ris):
    """OpenMRS copies the text into the record that is kept, under another id."""
    ris.report.update(impression=LONG, openmrs_order_id="ORDER-1")
    send(hub)
    ((old, text),) = openmrs.texts.items()
    openmrs.gone[old] = {
        "voided": True, "auditInfo": {"voidReason": "Merged from patient #1"}, "value": LONG,
        "concept": {"uuid": RADIOLOGY_RESULTS},
        "obsDatetime": text["effectiveDateTime"].replace("Z", ".000+0000")}
    openmrs.orders["ORDER-1"] = "pat-uuid-2"
    openmrs.texts = {"copy": {**text, "status": "amended", "subject": {"reference": "Patient/pat-uuid-2"},
                              "effectiveDateTime": text["effectiveDateTime"].replace("Z", "+00:00")}}
    ris.report.update(status="ADDENDUM", impression=LONG + "\n\n--- ADDENDUM ---\nLeft.")
    send(hub)
    (report,) = openmrs.reports.values()
    (text,) = openmrs.texts.values()
    assert text == linked_text(openmrs, report) and text["valueString"].endswith("Left.")
    assert report["subject"] == text["subject"] == {"reference": "Patient/pat-uuid-2"}


def test_text_removed_from_openmrs_does_not_block_the_addendum(hub, openmrs, ris):
    ris.report["impression"] = LONG
    send(hub)
    openmrs.texts.clear()
    send(hub)
    (report,) = openmrs.reports.values()
    assert linked_text(openmrs, report)["valueString"] == LONG


def test_lost_answer_does_not_duplicate_a_long_report(hub, openmrs, ris, world):
    ris.report["impression"] = LONG
    openmrs.lose_answer = True
    send(hub)
    openmrs.lose_answer = False
    retry(hub, world)
    assert openmrs.posts == 1
    assert len(openmrs.texts) == 1


def test_a_report_goes_to_the_patient_of_the_order(hub, openmrs, ris):
    """DEF-116: the RIS has the number of the day of the order. It was a mistake, corrected
    in OpenMRS since, and another patient has it now."""
    ris.report.update(openmrs_order_id="ORDER-1", mrn="MRN-1")
    openmrs.patients["MRN-1"] = ["pat-uuid-2"]
    send(hub)
    (report,) = openmrs.reports.values()
    assert report["subject"] == {"reference": "Patient/pat-uuid-1"}


def test_a_report_whose_number_leads_to_nobody_any_more(hub, openmrs, ris):
    ris.report.update(openmrs_order_id="ORDER-1", mrn="MRN-1")
    openmrs.patients.clear()
    send(hub)
    assert len(openmrs.reports) == 1


@pytest.mark.parametrize("name,sent", [("DIALLO^AWA", 1), ("SOW^AWA", 0)])
def test_a_report_whose_order_was_deleted_goes_to_the_same_person_only(hub, openmrs, ris, name, sent):
    ris.report.update(openmrs_order_id="ORDER-GONE", patient_name=name)
    openmrs.identity = {"name": [{"family": "Diallo", "given": ["Awa"]}], "birthDate": "1985-03-05"}
    send(hub)
    assert len(openmrs.reports) == sent
    assert ["order was deleted" in r["detail"] for r in hub.rows(
        event_type="fhir_push_failed", resource_id="42")] == [True] * (1 - sent)


@pytest.mark.parametrize("birth_date", ["1985-03-05", None])
def test_a_report_without_an_order_whose_number_is_another_patient_s(hub, openmrs, ris, birth_date):
    ris.report.update(patient_name="DIALLO^AWA", birth_date=birth_date)
    openmrs.identity = {"name": [{"family": "Durand", "given": ["Paul"]}], "birthDate": "1950-01-01"}
    send(hub)
    assert openmrs.reports == {}
    (row,) = hub.rows(event_type="fhir_push_failed", resource_id="42")
    assert "another patient" in row["detail"]


@pytest.mark.parametrize("said,conclusion", [
    ({"recommendation": "Biopsy within 7 days."},
     "Pulmonary nodule.\n\n--- RECOMMENDATION ---\nBiopsy within 7 days."),
    ({"impression": None}, "8 mm nodule."),
    ({"impression": "  ", "recommendation": "Biopsy."}, "8 mm nodule.\n\n--- RECOMMENDATION ---\nBiopsy."),
    # The addendum comes last: it may change the recommendation.
    ({"recommendation": "Biopsy.", "impression": "Nodule.\n\n--- ADDENDUM 2026-12-26 - A. Lee ---\nNo biopsy."},
     "Nodule.\n\n--- RECOMMENDATION ---\nBiopsy.\n\n--- ADDENDUM 2026-12-26 - A. Lee ---\nNo biopsy."),
    ({"impression": "\n\n--- ADDENDUM 2026-12-26 - A. Lee ---\nLeft lung."},
     "8 mm nodule.\n\n--- ADDENDUM 2026-12-26 - A. Lee ---\nLeft lung."),
    ({"recommendation": " "}, "Pulmonary nodule."),
])
def test_the_clinician_reads_all_that_the_radiologist_concluded(hub, openmrs, ris, said, conclusion):
    """DEF-120: OpenMRS shows the conclusion of a report, and nothing else."""
    ris.report.update(said)
    send(hub)
    (report,) = openmrs.reports.values()
    assert report["conclusion"] == conclusion
