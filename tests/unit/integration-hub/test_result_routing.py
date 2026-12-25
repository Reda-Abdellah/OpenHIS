"""DEF-054: a result of OpenELIS is filed under the right OpenMRS patient.

OpenELIS names the patient by its own id. OpenMRS answers 201 to a report about
a patient it does not have, and files it under nobody.
"""
import pytest

LINK = "http://openelis-global.org/pat_stNumber"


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
    assert "lab_result.ready" not in hub.topics()
    (row,) = hub.rows(resource_id="LAB-1")
    assert (row["event_type"], row["status"]) == ("result_route_failed", "failed")
    assert row["detail"]


def test_a_result_is_filed_once_its_patient_is_linked(world, start):
    world.oe_patients = [oe_patient("oe-9")]
    hub = start()
    hub.poll()
    assert world.reports == []
    world.oe_patients[0] = oe_patient("oe-9", "PAT-9")
    world.now += 20
    hub.poll()
    assert [r["subject"]["reference"] for r in world.reports] == ["Patient/PAT-9"]
    assert "lab_result.ready" in hub.topics()
