"""DEF-054: a result of OpenELIS is filed under the right OpenMRS patient.

OpenELIS names the patient by its own id. OpenMRS answers 201 to a report about
a patient it does not have, and files it under nobody.

DEF-085: its value is there too, and is the one the laboratory last validated.
"""
import json

import pytest

LINK = "http://openelis-global.org/pat_stNumber"
HB   = "HGB(Whole Blood)"     # the name OpenELIS gives to the test 718-7


def concept(n, datatype, units=None, mapped="SAME-AS", decimals=True):
    """A concept of OpenMRS for the code 718-7."""
    return {"uuid": f"{n}".ljust(36, "A"), "units": units, "datatype": {"name": datatype},
            "mappings": [{"conceptMapType": {"name": mapped},
                          "conceptReferenceTerm": {"code": "718-7"}}], "decimals": decimals}


def oe_patient(oe_id, *openmrs_ids, **fields):
    """As in the FHIR store of OpenELIS, with the identifiers it adds itself."""
    return {"resourceType": "Patient", "id": oe_id, "identifier": [
        {"use": "usual", "system": "http://openelis-global.org/pat_guid", "value": oe_id},
        *({"system": LINK, "value": i} for i in openmrs_ids)], **fields}


def test_a_result_is_filed_under_the_linked_patient(world, start):
    hub = start()
    hub.poll()
    (report,) = world.reports
    assert report["subject"] == {"reference": "Patient/PAT-9"}
    assert (report["status"], report["code"]["coding"][0]["code"]) == ("final", "718-7")
    # The row V&V S2.6 looks for.
    assert [(e["direction"], e["status"]) for e in hub.rows(resource_id="LAB-1")] == [
        ("oe→omrs", "ok")]


@pytest.mark.parametrize("patients", [
    [],
    [oe_patient("oe-9")],                                        # typed in by the laboratory
    [oe_patient("oe-9", "PAT-9", "PAT-1")],
    [oe_patient("oe-9", "PAT-9"), oe_patient("oe-10", "PAT-9")],
    [oe_patient("oe-9", "PAT-9", active=False)],                 # merged, or deleted
    [oe_patient("oe-9", "PAT-GONE")],                            # OpenMRS does not have it
], ids=["unknown", "not linked", "two links", "shared link", "inactive", "gone"])
def test_a_result_without_a_certain_patient_is_a_failure(world, start, patients):
    world.oe_patients = patients
    world.patient = {**world.patient, "id": "PAT-2"}
    world.orders.clear()
    hub = start()
    hub.poll()
    assert world.reports == []
    (row,) = hub.rows(resource_id="LAB-1")
    assert (row["event_type"], row["status"]) == ("result_route_failed", "failed")
    assert row["detail"]


def merged(world, reason="Merged with patient #8", number=8, **kept):
    """OpenMRS has merged PAT-9, Awa Sow, into another record."""
    world.oe_patients = [oe_patient(
        "oe-9", "PAT-9", name=[{"family": "Sow", "given": ["Awa"]}], birthDate="1990-02-01")]
    world.oe_patients[0]["identifier"].append(
        {"system": "http://openelis-global.org/pat_subjectNumber", "value": "MRN-9"})
    world.merge({"resourceType": "Patient", "id": "PAT-KEPT", "birthDate": "1990-02-01",
                 "name": [{"family": "Sow", "given": ["Awa"]}],
                 "identifier": [{"value": "MRN-8"}, {"value": "MRN-9"}], **kept}, reason, number)


PAUL = {"name": [{"family": "Durand", "given": ["Paul"]}], "birthDate": "1950-01-01"}


@pytest.mark.parametrize("number,kept", [
    (8, {}),
    (8, PAUL),      # OpenMRS says that it is the one: the first record had a wrong name
    (12, {}),       # number 8 was merged into this one
])
def test_a_result_follows_a_patient_merged_in_openmrs(world, start, number, kept):
    """DEF-121"""
    merged(world, number=number, **kept)
    hub = start()
    hub.poll()
    (report,) = world.reports
    assert report["subject"] == {"reference": "Patient/PAT-KEPT"}
    assert [v["subject"] for v in world.values.values()] == [{"reference": "Patient/PAT-KEPT"}]
    assert not hub.rows(resource_id="LAB-1", status="failed")


@pytest.mark.parametrize("cut_off", [False, True])
def test_a_result_corrected_after_the_merge_replaces_the_first_one(world, start, cut_off):
    """DEF-121: OpenMRS made a copy of the first one. The other results of the report stay."""
    world.oe_reports["LAB-1"] = {**world.oe_reports["LAB-1"], "result": [
        {"reference": "Observation/obs-1"}, {"reference": "Observation/obs-2"}]}
    world.validate("11.2", oid="obs-2")
    hub = start()
    hub.poll()
    merged(world)
    world.validate("8.4")
    world.now += 60
    if cut_off:         # the new value is filed, not yet the report
        world.broken = "DiagnosticReport"
        world.lost_answer = "Observation"
    hub.poll()
    if cut_off:
        world.broken = None
        world.now += 20
        hub.poll()
    assert sorted(world.shown()) == [(8.4, "g/dL"), (11.2, "g/dL")]
    (report,) = world.reports
    assert (report["subject"], report["status"]) == ({"reference": "Patient/PAT-KEPT"}, "amended")
    assert {r["reference"].split("/")[1] for r in report["result"]} == set(world.values)

    world.validate("8.6")
    world.now += 60
    hub.poll()
    assert sorted(world.shown()) == [(8.6, "g/dL"), (11.2, "g/dL")]


@pytest.mark.parametrize("reason,number,kept", [
    ("Entered twice", 8, {}),                                               # deleted
    ("Merged with patient #8", 8, {"identifier": [{"value": "MRN-8"}]}),
    ("Merged with patient #8", 12, PAUL),                                   # who has the number now
    ("Merged with patient #8", 12, {"name": [{"family": "Sow", "given": ["Moussa"]}], "birthDate": None}),
])
def test_a_result_does_not_follow_a_number_alone(world, start, reason, number, kept):
    merged(world, reason, number, **kept)
    hub = start()
    hub.poll()
    assert world.reports == [] and world.values == {}
    (row,) = hub.rows(resource_id="LAB-1")
    assert row["event_type"] == "result_route_failed" and "the patient of this result" in row["detail"]


def test_a_result_is_filed_once_its_patient_is_linked(world, start):
    world.oe_patients = [oe_patient("oe-9")]
    hub = start()
    hub.poll()
    assert world.reports == []
    world.oe_patients[0] = oe_patient("oe-9", "PAT-9")
    world.now += 20
    hub.poll()
    assert [r["subject"]["reference"] for r in world.reports] == ["Patient/PAT-9"]
    assert hub.topics().count("lab_result.ready") == 1


# ── DEF-085: values ─────────────────────────────────────────────────────────

def linked(world):
    """The values that the reports of OpenMRS refer to."""
    return [r["reference"].removeprefix("Observation/")
            for report in world.reports for r in report.get("result", [])]


@pytest.mark.parametrize("lost", ["Observation", "DiagnosticReport"])
def test_a_lost_answer_shows_nothing_twice(world, start, lost):
    """DEF-102: OpenMRS has it, and the hub was cut off before it knew."""
    world.lost_answer = lost
    hub = start()
    hub.poll()
    assert hub.rows(event_type="result_route_failed")
    world.now += 60
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")]
    assert len(world.reports) == 1 and linked(world) == list(world.values)
    assert not hub.rows(event_type="value_route_failed")


def test_the_same_value_of_another_order_is_another_result(world, start):
    hub = start()
    hub.poll()
    [first] = world.oe_reports.values()
    world.oe_reports["dr-2"] = {**first, "id": "dr-2", "result": [{"reference": "Observation/obs-2"}]}
    world.validate("7.9", "obs-2")
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")] * 2
    assert len(world.reports) == 2 and sorted(linked(world)) == sorted(world.values)


def value_rows(hub):
    return [(r["status"], r["detail"]) for r in reversed(hub.rows(event_type="value_route_failed"))]


def test_the_value_of_a_result_is_in_the_record(world, start):
    hub = start()
    hub.poll()
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")]
    (value,) = world.values.values()
    assert value["subject"] == {"reference": "Patient/PAT-9"}
    assert (value["status"], value["effectiveDateTime"]) == ("final", "2026-12-27T00:00:00+00:00")
    assert linked(world) == [value["id"]]
    assert hub.topics().count("lab_result.ready") == 1


@pytest.mark.parametrize("value,unit,catalog,held,shown", [
    ("7.9", None, "g/dl", concept(21, "Numeric", "g/dL"), (7.9, "g/dL")),
    (7.9, "g/dl", None, concept(21, "Numeric", "g/dL"), (7.9, "g/dL")),      # a numeric test
    (85, None, None, concept(21, "Numeric", ""), (85, "")),
    ("No ova seen", None, "n/a", concept(21, "Text"), ("No ova seen", None)),
    ("<0.5", None, "g/dl", concept(21, "Text"), ("<0.5 g/dl", None)),        # nothing else says it
    ("7.9", None, "g/dl", concept(21, "Text"), ("7.9 g/dl", None)),
    # refused
    ("79", None, "g/l", concept(21, "Numeric", "g/dL"), None),
    (79, "g/l", None, concept(21, "Numeric", "g/dL"), None),
    ("7.9", None, "n/a", concept(21, "Numeric", "g/dL"), None),
    ("7,9", None, "g/dl", concept(21, "Numeric", "g/dL"), None),
    ("<0.5", None, "g/dl", concept(21, "Numeric", "g/dL"), None),
    ("7.9", None, "g/dl", concept(21, "Numeric", "g/dL", decimals=False), None),
    ("7.9", None, "g/dl", concept(21, "Numeric", "g/dL", "NARROWER-THAN"), None),
])
def test_a_value_is_filed_as_the_laboratory_gave_it_or_not_at_all(
        world, start, value, unit, catalog, held, shown):
    world.catalog = [("718-7", HB, catalog)]
    world.concepts["718-7"] = [held]
    world.validate(value, unit=unit)
    hub = start()
    hub.poll()
    assert world.shown() == ([shown] if shown else [])
    # Refused or not, the report is there.
    assert len(world.reports) == 1
    assert [status for status, _ in value_rows(hub)] == ([] if shown else ["failed"])


def test_the_unit_is_the_one_of_the_same_test(world, start):
    """Two tests of the catalogue of OpenELIS have the code 731-0, in /mm3 and in %."""
    world.catalog = [("718-7", "HGB(Plasma)", "g/l"), ("718-7", HB, "g/dl"), ("718-7", HB, "g/dl")]
    start().poll()
    assert world.shown() == [(7.9, "g/dL")]


@pytest.mark.parametrize("catalog", [
    [], [("718-7", "HGB(Plasma)", "g/dl")], [("718-7", HB, "g/dl"), ("718-7", HB, "g/l")]],
    ids=["no test", "another test", "two units"])
def test_an_uncertain_unit_is_not_guessed(world, start, catalog):
    world.catalog = catalog
    hub = start()
    hub.poll()
    assert world.shown() == []
    [(_, detail)] = value_rows(hub)
    assert HB in detail and "unit" in detail


@pytest.mark.parametrize("missing", ["code", "date", "value"])
def test_an_incomplete_result_is_not_completed(world, start, missing):
    result = world.results["obs-1"]
    if missing == "code":
        del result["code"]["coding"][0]["code"]
    else:
        del result[{"date": "effectiveDateTime", "value": "valueString"}[missing]]
    hub = start()
    hub.poll()
    assert world.shown() == [] and len(world.reports) == 1
    [(_, detail)] = value_rows(hub)
    assert HB in detail and missing in detail


def test_a_refused_value_says_why_and_can_be_sent_again(world, start):
    world.concepts["718-7"] = [concept(21, "Numeric", "g/dL", decimals=False)]
    hub = start()
    for _ in range(12):
        hub.poll()
        world.now += 300
    rows = hub.rows(resource_id="LAB-1", status="failed")
    assert [r["event_type"] for r in rows] == ["retry_continues", "value_route_failed"]
    assert "718-7 (HGB(Whole Blood))" in rows[1]["detail"]
    assert "Assigning decimal value is not allowed" in rows[1]["detail"]

    world.concepts["718-7"][0]["decimals"] = True       # the site corrects its dictionary
    hub.poll(True)
    assert world.shown() == [(7.9, "g/dL")]
    assert len(world.reports) == 1 and len(linked(world)) == 1
    assert hub.topics().count("lab_result.ready") == 1


def test_a_coded_result_is_reported_once(world, start):
    """OpenMRS has its own answers, and nothing says which one is this one."""
    world.concepts["718-7"] = [concept(21, "Coded")]
    world.validate({"coding": [{"system": "http://openelis-global.org/dictionary_entry",
                                "code": "Detected", "display": "Detected"}]})
    hub = start()
    for _ in range(3):
        hub.poll()
        world.now += 300
    assert len(world.reports) == 1 and world.shown() == []
    [(status, _)] = value_rows(hub)
    assert status == "not_supported"


def test_a_test_without_concept_names_its_code(world, start):
    """OpenMRS refuses the report itself: HTTP 422 alone would not say what to do."""
    held = world.concepts.pop("718-7")
    hub = start()
    hub.poll()
    (row,) = hub.rows(resource_id="LAB-1")
    assert (row["event_type"], row["status"]) == ("result_route_failed", "failed")
    assert "no concept for code 718-7 (HGB(Whole Blood))" in row["detail"]
    assert "HTTP 422" in row["detail"]
    world.concepts["718-7"] = held
    world.now += 20
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")]
    assert len(world.reports) == 1


def test_a_retry_does_not_file_a_value_twice(world, start):
    world.broken = "DiagnosticReport"
    hub = start()
    hub.poll()
    assert world.reports == []
    world.broken = None
    world.now += 20
    start().poll()
    assert world.shown() == [(7.9, "g/dL")]
    assert linked(world) == list(world.values)


# ── corrections ─────────────────────────────────────────────────────────────

def correct(world, value, **kwargs):
    """The laboratory types another value; it is not validated yet."""
    world.now += 3600
    world.validate(value, status="preliminary", **kwargs)


def test_a_corrected_result_replaces_the_previous_one(world, start):
    hub = start()
    hub.poll()
    correct(world, "8.4")
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")], "the new value is not validated yet"

    world.validate("8.4")
    hub.poll()
    hub.poll()
    assert world.shown() == [(8.4, "g/dL")]
    assert linked(world) == list(world.values)
    (report,) = world.reports
    (value,) = world.values.values()
    assert (report["status"], value["status"]) == ("amended", "amended")
    assert report["subject"] == {"reference": "Patient/PAT-9"}
    assert hub.topics().count("lab_result.ready") == 2

    correct(world, "7.9")
    world.validate("7.9")       # the first one was right
    hub.poll()
    assert world.shown() == [(7.9, "g/dL")]


def test_a_value_that_was_wrong_does_not_stay(world, start):
    """OpenMRS cannot hold the correction: no value is better than the wrong one."""
    hub = start()
    hub.poll()
    correct(world, "haemolysed")
    world.validate("haemolysed")
    hub.poll()
    assert world.shown() == []
    assert linked(world) == []
    assert world.reports[0]["status"] == "amended"
    assert [status for status, _ in value_rows(hub)] == ["failed"]


def test_an_unreadable_answer_is_not_a_refusal(world, start):
    """The correction waits; the value in the record is not removed for that."""
    hub = start()
    hub.poll()
    correct(world, "8.4")
    world.validate("8.4")
    held, world.concepts["718-7"] = world.concepts["718-7"], [{}]
    hub.poll()
    world.concepts["718-7"] = held
    assert world.shown() == [(7.9, "g/dL")]
    world.now += 20
    hub.poll()
    assert world.shown() == [(8.4, "g/dL")]


def test_a_correction_interrupted_half_way_is_completed(world, start):
    hub = start()
    hub.poll()
    correct(world, "8.4")
    world.validate("8.4")
    world.broken = "DiagnosticReport"
    hub.poll()
    world.broken = None
    world.now += 20
    hub.poll()
    assert world.shown() == [(8.4, "g/dL")]
    assert linked(world) == list(world.values)


def test_a_value_being_corrected_is_not_sent(world, start):
    """The first delivery failed; when the retry comes, the laboratory is at work."""
    world.up["openmrs_write"] = False
    hub = start()
    hub.poll()
    world.up["openmrs_write"] = True
    correct(world, "8.4")
    hub.poll()
    assert world.shown() == [] and world.reports == []
    world.validate("8.4")
    hub.poll()
    assert world.shown() == [(8.4, "g/dL")]


# ── DEF-087: many results at once ───────────────────────────────────────────

def another_result(world, n, value):
    world.oe_reports[f"LAB-{n}"] = {**world.oe_reports["LAB-1"], "id": f"LAB-{n}",
                                    "result": [{"reference": f"Observation/obs-{n}"}]}
    world.validate(value, f"obs-{n}")


def test_results_validated_together_all_arrive(world, start):
    """A blood count is 15 of them."""
    world.page = 2
    for n in range(2, 8):
        another_result(world, n, f"{n}.5")
    hub = start()
    hub.poll()
    assert sorted(v for v, _ in world.shown()) == [2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 7.9]
    assert len(world.reports) == 7
    world.now += 3600
    hub.poll()
    assert len(world.reports) == 7


def test_results_validated_while_the_hub_was_stopped_arrive(world, start):
    start().poll()
    world.now += 3 * 24 * 3600
    another_result(world, 2, "9.1")
    world.now += 24 * 3600
    start().poll()
    assert [v for v, _ in world.shown()] == [7.9, 9.1]


def test_no_value_in_the_audit_log(world, start):
    world.concepts["718-7"] = [concept(21, "Numeric", "g/dL", decimals=False)]
    world.validate("123.75")
    hub = start()
    hub.poll()
    assert "123" not in json.dumps([{k: v for k, v in r.items() if k != "ts"} for r in hub.rows()])
