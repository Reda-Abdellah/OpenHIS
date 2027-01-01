"""DEF-123: the imaging reports of a patient that OpenMRS merges stay in the record that is gone.
DEF-127: the MPI did not know of the merge. DEF-129: the patient portal showed nothing of what the
laboratory had under the record that is gone."""
import importlib

import fakeredis
import httpx
import pytest

AWA = {"name": [{"family": "Sow", "given": ["Awa"]}], "birthDate": "1990-02-01"}
FIRST = {"resourceType": "Patient", "id": "PAT-9", "identifier": [{"value": "MRN-9"}], **AWA}
KEPT = {"resourceType": "Patient", "id": "PAT-KEPT",
        "identifier": [{"value": "MRN-8"}, {"value": "MRN-9"}, {"value": "HOSP-9"}], **AWA}
LAST = {"resourceType": "Patient", "id": "PAT-LAST",
        "identifier": [{"value": "MRN-7"}, *KEPT["identifier"]], **AWA}


@pytest.fixture
def ris(keycloak):
    """Two exams reported, under two numbers of one patient, and one that is not."""
    who = {"patient_name": "Sow, Awa", "birth_date": "1990-02-01", "modality": "CR", "body_part": "CHEST",
           "accession_number": "", "created_at": "2026-12-24 10:00:00"}
    exams = [{"id": 41, "mrn": "HOSP-9", "report_status": "FINAL"}, {"id": 42, "mrn": "MRN-9", "report_status": "FINAL"},
             {"id": 43, "mrn": "MRN-9", "report_status": "DRAFT"}]

    def answer(req):
        if ris.down:
            return httpx.Response(503)
        if req.url.path == "/api/orders":
            return httpx.Response(200, json=[
                {**who, "updated_at": "2026-12-25 10:00:00", "status": "COMPLETED", **e}
                for e in exams if e["mrn"] == req.url.params["mrn"]])
        [exam] = [e for e in exams if req.url.path == f"/api/reports/order/{e['id']}"]
        assert exam["report_status"] == "FINAL"
        return httpx.Response(200, json={
            "id": exam["id"] + 100, "order_id": exam["id"], "status": "FINAL", "mrn": exam["mrn"], **who,
            "radiologist": "r.test", "findings": "", "impression": f"Report of {exam['id']}.", "recommendation": "",
            "finalized_at": "2026-12-25 10:00:00", "updated_at": "2026-12-25 10:00:00"})
    ris = keycloak.route(host="ris").mock(side_effect=answer)
    ris.down, ris.exams = False, exams
    return ris


@pytest.fixture
def filed(world, start, ris):
    """A hub that has filed the reports of Awa Sow, before the merge."""
    hub = start()
    for who, number in (("PAT-KEPT", 8), ("PAT-LAST", 7)):
        world.gone[who] = {"voided": False, "auditInfo": {}, "patientId": number}
    for order, number in ((42, "MRN-9"), (41, "HOSP-9")):       # the hospital gave her another one
        see(world, {**FIRST, "identifier": [{"value": number}]})
        hub.poll()
        hub.run(hub.worker.delivery.deliver, "report-final", str(order), {"order_id": order})
    assert subjects(world) == ["Patient/PAT-9"] * 2
    return hub


def see(world, patient):
    """What the next poll lists."""
    world.patient, world.recent = patient, [patient["id"]]
    world.now += 60


def subjects(world):
    return [r["subject"]["reference"] for r in world.reports if r.get("conclusion")]


def test_they_follow_the_patient(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2
    rows = filed.rows(event_type="patient_merged", resource_id="PAT-9 into PAT-KEPT", status="ok")
    assert sorted(r["direction"] for r in rows) == ["omrs→hub", "omrs→mpi"]

    before = ris.call_count
    filed.poll()
    assert ris.call_count == before                 # once is enough


@pytest.mark.parametrize("seen_between", [True, False])
def test_the_record_that_was_kept_is_merged_too(world, filed, seen_between):
    world.merge(KEPT)
    if seen_between:
        see(world, KEPT)
        filed.poll()
    world.merge(LAST, "Merged with patient #7", 7, gone="PAT-KEPT")
    see(world, LAST)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-LAST"] * 2


def test_the_ris_was_down(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    ris.down = True
    filed.poll()
    assert subjects(world) == ["Patient/PAT-9"] * 2
    assert filed.rows(event_type="merge_not_followed", status="failed")
    ris.down = False
    world.now += 60
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2


def test_a_number_that_moved_is_not_a_merge(world, filed, ris):
    """It was given to PAT-9 by mistake: the report stays there."""
    world.gone["PAT-9"] = {"voided": False, "auditInfo": {}}
    see(world, KEPT)
    before = ris.call_count
    filed.poll()
    assert ris.call_count == before and subjects(world) == ["Patient/PAT-9"] * 2


def told_to_the_mpi(hub):
    return [p for t, p in hub.published if t == "patient.merge_seen"]


def test_the_mpi_is_told_once(world, filed):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    filed.poll()
    assert told_to_the_mpi(filed) == [{"surviving_omrs_id": "PAT-KEPT", "retired_omrs_id": "PAT-9"}]


def test_the_mpi_is_told_on_a_site_without_imaging(world, filed, ris, monkeypatch):
    monkeypatch.setattr(filed.worker, "is_deployed", lambda profile: profile == "emr")
    world.merge(KEPT)
    see(world, KEPT)
    before = ris.call_count
    filed.poll()
    assert len(told_to_the_mpi(filed)) == 1
    assert ris.call_count == before and not filed.rows(event_type="merge_not_followed")


@pytest.fixture
def laboratory(world, filed):
    """The laboratory has one result for each record. Returns what the portal reads."""
    [first], [result] = world.oe_patients, world.oe_reports.values()        # of PAT-9
    world.oe_patients += [
        {**first, "id": f"oe-{n}", "identifier": [{**first["identifier"][0], "value": who}]}
        for n, who in ((8, "PAT-KEPT"), (7, "PAT-LAST"))]
    world.oe_reports = {f"LAB-{n}": {**result, "id": f"LAB-{n}", "subject": {"reference": f"Patient/oe-{n}"},
                                     "issued": f"2026-12-1{n}T08:00:00Z"} for n in (7, 8, 9)}
    context = importlib.import_module("app.routers.context")

    def read(patient):
        world.patient = patient
        answer = filed.run(context.get_patient_lab_reports, patient["id"], {"sub": "portal"})
        return [r["id"] for r in answer["reports"]]
    return read


def test_the_portal_shows_the_results_of_both_records(world, filed, laboratory):
    assert laboratory(KEPT) == ["LAB-8"]
    world.merge(KEPT)
    assert laboratory(KEPT) == ["LAB-9", "LAB-8"]           # the latest first
    see(world, KEPT)
    filed.poll()
    world.merge(LAST, "Merged with patient #7", 7, gone="PAT-KEPT")
    assert laboratory(LAST) == ["LAB-9", "LAB-8", "LAB-7"]


def replaced_by(other):
    return {"active": False, "link": [{"other": {"reference": f"Patient/{other}"}, "type": "replaced-by"}]}


def refused(laboratory, patient, status=409):
    with pytest.raises(Exception) as answer:
        laboratory(patient)
    return answer.value.status_code == status


def test_the_laboratory_merged_them_too_or_never_had_the_first_one(world, laboratory):
    world.merge(KEPT)
    world.oe_patients[0] |= replaced_by("oe-8")
    assert laboratory(KEPT) == ["LAB-9", "LAB-8"]
    del world.oe_patients[0]
    assert laboratory(KEPT) == ["LAB-8"]


def test_the_laboratory_merged_them_the_other_way(world, laboratory):
    world.merge(KEPT)
    world.oe_patients[1] |= replaced_by("oe-9")
    assert laboratory(KEPT) == ["LAB-9", "LAB-8"]


@pytest.mark.parametrize("change", [replaced_by("oe-77"), {"active": False}])
def test_the_laboratory_says_that_it_is_somebody_else(world, laboratory, change):
    """It merged the record that is gone into the one of another person, or deleted it."""
    world.merge(KEPT)
    world.oe_patients[0] |= change
    assert refused(laboratory, KEPT)


def test_the_first_owner_of_the_number_was_merged_into_somebody_else(world, filed, laboratory):
    """Neither shown nor left out in silence, until the hub knows who that is."""
    world.merge(KEPT, "Merged with patient #66")
    assert refused(laboratory, KEPT)
    world.gone["PAT-66"] = {"voided": False, "auditInfo": {}, "patientId": 66}
    world.registry = [{**KEPT, "id": "PAT-66", "identifier": [{"value": "MRN-66"}]}]
    filed.poll()
    assert laboratory(KEPT) == ["LAB-8"]        # the number had moved before this merge
    see(world, KEPT)
    filed.poll()
    assert told_to_the_mpi(filed) == [{"surviving_omrs_id": "PAT-66", "retired_omrs_id": "PAT-9"}]


def test_a_number_that_the_staff_removed_after_the_merge(world, filed, laboratory):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    assert laboratory({**KEPT, "identifier": [{"value": "MRN-8"}]}) == ["LAB-9", "LAB-8"]


def test_a_merge_that_no_number_tells(world, filed, ris, laboratory):
    """The number of PAT-9 was corrected just before: the hub knows nobody with this one."""
    kept = {**KEPT, "identifier": [{"value": "MRN-8"}, {"value": "NEW-9"}]}
    world.merge(kept)
    world.registry = [kept]
    see(world, kept)
    filed.poll()
    assert laboratory(kept) == ["LAB-9", "LAB-8"]
    assert told_to_the_mpi(filed) == [{"surviving_omrs_id": "PAT-KEPT", "retired_omrs_id": "PAT-9"}]
    told = len(filed.published)
    filed.poll()
    assert len(filed.published) == told


def test_a_record_that_openmrs_restored(world, filed, laboratory):
    world.merge(KEPT)
    assert laboratory(KEPT) == ["LAB-9", "LAB-8"]
    world.gone["PAT-9"] |= {"voided": False, "auditInfo": {}}
    assert laboratory(KEPT) == ["LAB-8"]


def test_the_hub_lost_its_memory_and_the_mpi_is_down(world, filed, laboratory):
    """It cannot tell who had the numbers: that is not "nobody"."""
    world.merge(KEPT)
    world.redis_server = fakeredis.FakeServer()
    world.mpi_links = None
    assert refused(laboratory, KEPT, 503)
    world.mpi_links = [{"system_id": "PAT-9", "first_mrn": "MRN-9"}, {"system_id": "PAT-KEPT", "first_mrn": "MRN-8"}]
    assert laboratory(KEPT) == ["LAB-9", "LAB-8"]


def test_a_long_history_is_whole(world, laboratory):
    [one] = [r for r in world.oe_reports.values() if r["id"] == "LAB-8"]
    world.oe_reports |= {f"OLD-{n}": {**one, "id": f"OLD-{n}"} for n in range(250)}
    assert len(laboratory(KEPT)) == 251


def test_a_record_that_openmrs_cannot_read_does_not_stop_the_others(world, filed):
    world.broken_records = {"PAT-BAD"}
    world.registry = [{**KEPT, "id": who, "identifier": [{"value": who}]} for who in ("PAT-BAD", "PAT-OK")]
    filed.poll()
    assert filed.rows(event_type="patient_synced", resource_id="PAT-OK", status="ok")


@pytest.fixture
def exams(world, filed):
    """What the portal reads of the RIS, for this patient."""
    context = importlib.import_module("app.routers.context")

    def read(patient):
        world.patient, world.recent, world.kept = patient, [patient["id"]], world.kept and patient
        return [o["id"] for o in filed.run(context.get_patient_imaging, patient["id"], {"sub": "portal"})]
    return read


def test_an_exam_under_a_previous_number_must_be_hers_for_certain(filed, ris, exams):
    """Somebody else may have this number now, and an exam that the RIS alone knows."""
    ris.exams += [{"id": n, "mrn": "MRN-9", "report_status": "", **who} for n, who in (
        (51, {"patient_name": "Ba, Ali"}), (52, {"birth_date": None}), (53, {}), (54, {"birth_date": "1950-07-09"}))]
    assert exams({**FIRST, "identifier": [{"value": "NEW-9"}]}) == [41, 42, 43, 53]


def test_the_portal_shows_the_exams_of_the_previous_numbers(world, filed, exams):
    """The RIS keeps the number of the day of the exam."""
    now = [{"value": "NEW-9"}]
    assert exams({**FIRST, "identifier": now}) == [41, 42, 43]          # corrected, without a merge
    world.merge(KEPT)
    assert exams(KEPT) == [42, 43, 41]
    see(world, KEPT)
    filed.poll()
    assert exams({**KEPT, "identifier": [{"value": "MRN-8"}]}) == [41, 42, 43]      # removed after it
    assert exams({**LAST, "name": [{"family": "Ba", "given": ["Ali"]}], "identifier": [{"value": "MRN-7"}]}) == []
