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
            "openmrs_order_id": exam.get("openmrs_order_id"),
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
    hub.ris = ris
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
    """PAT-9 had a number of the second one first."""
    world.broken_records = {"PAT-BAD", "PAT-9"}
    world.registry = [{**KEPT, "id": who, "identifier": [{"value": who}, {"value": "HOSP-9"}]}
                      for who in ("PAT-BAD", "PAT-KEPT", "PAT-OK")]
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


def has(*numbers):
    return {**KEPT, "identifier": [{"value": n} for n in numbers]}


def into(number):
    return {"voided": True, "auditInfo": {"voidReason": f"Merged with patient #{number}"}}


def test_the_first_owner_of_the_number_was_deleted_for_good(world, filed, laboratory, exams):
    filed.run(lambda: filed.worker._get_redis().delete("hub:internal-numbers"))     # as after an upgrade
    world.purged = {"PAT-9"}
    assert (laboratory(KEPT), exams(KEPT)) == (["LAB-8"], [42, 43, 41])


def test_deleted_patients_do_not_stop_the_search_for_merges(world, filed, laboratory):
    for n in range(3):
        see(world, {**KEPT, "id": f"PAT-T{n}", "identifier": [{"value": f"T-{n}"}]})
        filed.poll()
    filed.run(lambda: filed.worker._get_redis().delete("hub:internal-numbers"))     # as after an upgrade
    world.purged = {f"PAT-T{n}" for n in range(3)}
    kept = has("MRN-8", "NEW-9")
    world.merge(kept)
    world.registry = [kept]
    see(world, kept)
    filed.poll()
    assert laboratory(kept) == ["LAB-9", "LAB-8"]
    assert not filed.rows(event_type="poll_error")


def test_the_hub_lost_its_memory_and_the_record_where_it_went_is_gone_too(world, filed, laboratory):
    """PAT-9 went into #66, which went into #70: the MPI knows them. HOSP-9 had moved before."""
    world.gone |= {"PAT-9": {**into(66), "patientId": 9}, "PAT-66": {**into(70), "patientId": 66},
                   "PAT-70": {"voided": False, "auditInfo": {}, "patientId": 70}}
    world.redis_server = fakeredis.FakeServer()
    world.mpi_links = [{"system_id": who, "first_mrn": mrn} for who, mrn in (
        ("PAT-9", "HOSP-9"), ("PAT-66", "MRN-66"), ("PAT-KEPT", "MRN-8"), ("PAT-70", "MRN-70"))]
    mine = has("MRN-8", "HOSP-9")
    world.registry = [mine, {**KEPT, "id": "PAT-70", "identifier": [{"value": "MRN-70"}]}]
    see(world, mine)
    filed.poll()
    filed.poll()
    assert laboratory(mine) == ["LAB-8"]
    assert {"surviving_omrs_id": "PAT-KEPT", "retired_omrs_id": "PAT-9"} not in told_to_the_mpi(filed)


def test_the_hub_lost_its_memory_after_the_number_was_removed(world, filed, laboratory):
    world.merge(KEPT)
    world.registry = [has("MRN-8")]
    see(world, has("MRN-8"))
    world.redis_server = fakeredis.FakeServer()
    world.mpi_links = [{"system_id": "PAT-9", "first_mrn": "MRN-9"}, {"system_id": "PAT-KEPT", "first_mrn": "MRN-8"}]
    filed.poll()
    assert laboratory(has("MRN-8")) == ["LAB-9", "LAB-8"]


def test_the_mpi_is_not_told_of_a_pair_that_is_not_certain(world, filed):
    """The hub has not seen #66 yet. To confirm this pair would merge two people."""
    world.gone["PAT-9"] = {**into(66), "patientId": 9}
    see(world, has("MRN-8", "HOSP-9"))
    filed.poll()
    assert told_to_the_mpi(filed) == []


def test_the_first_read_after_the_second_merge(world, filed, laboratory):
    world.merge(KEPT)
    see(world, KEPT)
    filed.poll()
    last = {**LAST, "identifier": [{"value": "MRN-7"}, {"value": "MRN-8"}]}
    world.merge(last, "Merged with patient #7", 7, gone="PAT-KEPT")
    assert laboratory(last) == ["LAB-9", "LAB-8", "LAB-7"]


def test_a_record_restored_then_merged_into_another_one(world, filed, laboratory):
    world.merge(KEPT)
    world.registry = [KEPT]
    see(world, KEPT)
    filed.poll()
    world.gone["PAT-9"] |= {"voided": False, "auditInfo": {}}
    world.registry = [KEPT, {**FIRST, "identifier": [{"value": "NEW-9"}]}]
    filed.poll()
    world.gone["PAT-9"] |= into(7)
    last = {**LAST, "identifier": [{"value": "MRN-7"}]}
    world.registry = [KEPT, last]
    filed.poll()
    assert laboratory(last) == ["LAB-9", "LAB-7"]


def test_a_number_that_somebody_else_had_first(world, filed, ris, exams):
    """The hub asks for a number of their own: the exams done before must stay."""
    see(world, has("HOSP-9"))
    filed.poll()
    ris.exams += [{"id": 60, "mrn": "HOSP-9", "report_status": ""}]
    see(world, has("OWN-8"))
    filed.poll()
    assert 60 in exams(has("OWN-8"))


def test_the_reports_under_the_first_number_of_the_record_that_is_gone(world, filed):
    """OpenMRS only gives HOSP-9 to the record that is kept: it was corrected from MRN-9."""
    world.add_order("XRAY", concept_class="Radiology/Imaging Procedure")
    filed.ris.exams[1]["openmrs_order_id"] = "XRAY"
    kept = has("MRN-8", "HOSP-9")
    world.merge(kept)
    world.orders[-1]["subject"]["reference"] = "Patient/PAT-KEPT"
    see(world, kept)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2


def test_a_past_number_that_is_now_the_one_of_a_namesake(world, filed):
    """MRN-9 was given to PAT-9 by mistake. Exam 42 has no order in OpenMRS: nothing says whose it is."""
    kept = has("MRN-8", "HOSP-9")
    namesake = {**KEPT, "id": "PAT-Y", "identifier": [{"value": "MRN-9"}], "birthDate": "1950-07-09"}
    world.merge(kept)
    world.gone["PAT-Y"] = {"voided": False, "auditInfo": {}, "patientId": 5}
    world.holders = [kept, namesake]
    world.registry = [kept, namesake]
    see(world, kept)
    filed.poll()
    assert sorted(subjects(world)) == ["Patient/PAT-9", "Patient/PAT-KEPT"]
    assert not filed.rows(event_type="fhir_push_failed")


def test_a_namesake_gets_nothing_while_it_is_not_certain(world, filed):
    """HOSP-9 is now of a namesake, and PAT-9 went into a record that the hub has not seen."""
    mine = {**has("MRN-8", "HOSP-9"), "birthDate": "1950-07-09"}
    world.gone["PAT-9"] = {**into(66), "patientId": 9}
    see(world, mine)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-9"] * 2


def pairs(hub):
    return {(p["retired_omrs_id"], p["surviving_omrs_id"]) for p in told_to_the_mpi(hub)}


def test_the_mpi_is_told_of_each_merge_of_a_chain(world, filed):
    """Both between two polls, after the number of the one in the middle was corrected."""
    see(world, has("MRN-8"))
    filed.poll()
    world.merge(has("MRN-8", "MRN-9"))
    last = {**LAST, "identifier": [{"value": "MRN-7"}, {"value": "MRN-9"}, {"value": "NEW-8"}]}
    world.merge(last, "Merged with patient #7", 7, gone="PAT-KEPT")
    world.registry = [last]
    see(world, last)
    filed.poll()
    assert pairs(filed) == {("PAT-9", "PAT-LAST"), ("PAT-KEPT", "PAT-LAST")}


def test_the_mpi_is_told_of_a_merge_that_the_portal_saw_first(world, filed):
    """HOSP-9 goes back to PAT-Q. PAT-9 gets another number, and is merged at once."""
    see(world, has("MRN-8"))
    filed.poll()
    owner = {**KEPT, "id": "PAT-Q", "identifier": [{"value": "Q-1"}, {"value": "HOSP-9"}]}
    world.gone["PAT-Q"] = {"voided": False, "auditInfo": {}, "patientId": 4}
    kept = has("MRN-8", "NEW-9")
    world.merge(kept)
    filed.run(filed.worker.merged_records, owner)
    world.registry = [kept, owner]
    see(world, owner)
    filed.poll()
    assert pairs(filed) == {("PAT-9", "PAT-KEPT")}


def test_the_mpi_is_told_when_openmrs_failed_once(world, filed):
    see(world, has("MRN-8"))
    filed.poll()
    world.merge(has("MRN-8", "NEW-9"))
    world.registry = [has("MRN-8", "NEW-9")]
    world.fails_at = {"PAT-9": 2}
    for _ in range(2):
        see(world, has("MRN-8", "NEW-9"))
        filed.poll()
    assert pairs(filed) == {("PAT-9", "PAT-KEPT")}


def test_a_merge_during_a_long_review_is_not_forgotten(world, filed):
    """PAT-9 was on the first page, then it was merged and its number removed."""
    world.page_size = 1
    others = [{**LAST, "id": who, "identifier": [{"value": who}]} for who in ("PAT-A", "PAT-B")]
    world.gone["PAT-9"] = {"voided": False, "auditInfo": {}, "patientId": 9}
    world.registry = [{**FIRST, "identifier": [{"value": "HOSP-9"}]}, has("MRN-8"), others[0]]
    filed.poll()
    world.merge(KEPT)
    for kept in (KEPT, *[has("MRN-8")] * 6):
        world.registry = [kept, *others]
        see(world, kept)
        filed.poll()
        assert filed.run(filed.worker.merged_records, kept) == ["PAT-9"]


def test_an_exam_follows_a_chain_whose_numbers_were_removed(world, filed):
    world.add_order("XRAY", concept_class="Radiology/Imaging Procedure")
    filed.ris.exams[1]["openmrs_order_id"] = "XRAY"
    for kept, number, gone in ((KEPT, 8, "PAT-9"), (LAST, 7, "PAT-KEPT")):
        world.merge(kept, f"Merged with patient #{number}", number, gone=gone)
        world.orders[-1]["subject"]["reference"] = f"Patient/{kept['id']}"
        cleaned = {**kept, "identifier": kept["identifier"][:1]}
        world.registry = [cleaned]
        see(world, cleaned)
        filed.poll()
    assert "Patient/PAT-LAST" in subjects(world)


def test_the_review_sees_the_merge_before_the_numbers_do(world, filed):
    """It is recorded between the read of the recent patients and the last page of the review."""
    world.page_size = 1
    others = [{**LAST, "id": who, "identifier": [{"value": who}]} for who in ("PAT-A", "PAT-B")]
    world.gone["PAT-9"] = {"voided": False, "auditInfo": {}, "patientId": 9}
    world.registry = [has("MRN-8"), others[0], {**FIRST, "identifier": [{"value": "HOSP-9"}]}]
    see(world, has("MRN-8"))
    filed.poll()
    see(world, others[0])
    filed.poll()
    world.merge(KEPT)
    world.holders, world.recent, world.registry = [KEPT], [], [KEPT, *others]
    world.now += 60
    filed.poll()
    see(world, KEPT)
    filed.poll()
    assert subjects(world) == ["Patient/PAT-KEPT"] * 2


def test_the_hub_gets_to_know_the_record_in_the_middle(world, filed):
    """The RIS only has the year of birth: nothing moves before the hub knows, and everything after."""
    for exam in filed.ris.exams:
        exam["birth_date"] = "1990"
    see(world, has("MRN-8"))
    filed.poll()
    filed.run(lambda: filed.worker._get_redis().delete("hub:internal-numbers"))     # as after an upgrade
    world.merge(KEPT)
    world.merge(LAST, "Merged with patient #7", 7, gone="PAT-KEPT")
    world.registry = [LAST]
    for _ in range(2):
        see(world, LAST)
        filed.poll()
    assert subjects(world) == ["Patient/PAT-LAST"] * 2


def test_a_restored_record_that_the_portal_saw_first(world, filed, laboratory):
    """Merged, restored, seen by the portal, then merged elsewhere with a number that the hub never saw."""
    last = {**LAST, "identifier": [{"value": "MRN-7"}]}
    world.merge(has("MRN-8"))
    world.registry = [has("MRN-8"), last]
    see(world, has("MRN-8"))
    filed.poll()
    world.gone["PAT-9"] |= {"voided": False, "auditInfo": {}}
    world.registry = [has("MRN-8"), last, {**FIRST, "identifier": [{"value": "HOSP-9"}]}]
    filed.run(filed.worker.merged_records, has("MRN-8"))
    filed.poll()
    world.gone["PAT-9"] |= into(7)
    world.registry = [has("MRN-8"), last]
    filed.poll()
    assert pairs(filed) == {("PAT-9", "PAT-KEPT"), ("PAT-9", "PAT-LAST")}
    assert laboratory(last) == ["LAB-9", "LAB-7"]


def test_the_number_went_to_a_namesake_while_the_ris_was_down(world, filed, ris):
    world.merge(KEPT)
    see(world, KEPT)
    ris.down = True
    filed.poll()
    namesake = {**KEPT, "id": "PAT-Y", "identifier": [{"value": "MRN-9"}], "birthDate": "1950-07-09"}
    world.holders = world.registry = [has("MRN-8", "HOSP-9"), namesake]
    world.gone["PAT-Y"] = {"voided": False, "auditInfo": {}, "patientId": 5}
    ris.down = False
    for wait in (60, 3600):
        world.now += wait
        world.recent = []
        filed.poll()
    assert sorted(subjects(world)) == ["Patient/PAT-9", "Patient/PAT-KEPT"]
