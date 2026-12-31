"""A name, a birth date or a sex corrected in OpenMRS reaches the other applications
(DEF-111), and so do the patients that OpenMRS had before the hub (DEF-112).

The `world` of conftest.py answers as the real OpenELIS does: its patient page saves
the whole form, with the dates in the order of the site, and answers 200 to everything.
"""
import copy

import pytest

LILA = {"resourceType": "Patient", "id": "PAT-1", "identifier": [{"value": "MRN-1"}],
        "gender": "female", "birthDate": "1985-03-05",
        "name": [{"family": "Unknown", "given": ["Lila"]}]}


def corrected(hub):
    return [payload for topic, payload in hub.published if topic == "patient.corrected"]


def edit(world, **changes):
    """In OpenMRS: `family`, or any field of the resource."""
    world.patient = copy.deepcopy(world.patient)
    if "family" in changes:
        world.patient["name"][0]["family"] = changes.pop("family")
    world.patient |= changes


def in_openelis(world):
    [p] = [p for p in world.oe_patients if any(i["value"] == "PAT-1" for i in p["identifier"])]
    return p["name"][0]["given"][0], p["name"][0]["family"], p.get("birthDate"), p.get("gender")


def rows(hub, event="patient_corrected"):
    return sorted((e["direction"], e["status"]) for e in hub.rows(event_type=event))


@pytest.fixture
def known(world, start):
    """The hub, once everybody has the patient."""
    world.patient = copy.deepcopy(LILA)
    world.orders.clear()
    hub = start()
    hub.poll()
    assert in_openelis(world) == ("Lila", "Unknown", "1985-03-05", "female")
    assert corrected(hub) == [], "a new patient has nothing to correct"
    world.writes.clear()
    return hub


def test_a_corrected_patient_is_corrected_everywhere(world, known):
    world.laboratory["oe-1"] = {"mothersName": "Fatima"}
    edit(world, family="Benali", birthDate="1990-01-02")
    known.poll()
    assert in_openelis(world) == ("Lila", "Benali", "1990-01-02", "female")
    assert world.laboratory["oe-1"] == {"mothersName": "Fatima"}, "only the laboratory knows it"
    assert [p["name"] for p in world.partners.values()] == ["Lila Benali"]
    assert corrected(known) == [{
        "omrs_id": "PAT-1", "mrn": "MRN-1",
        "full_name": "Lila Benali", "firstname": "Lila", "lastname": "Benali",
        "birthdate": "1990-01-02", "sex": "female"}]
    assert rows(known) == [("omrs→odoo", "ok"), ("omrs→oe", "ok")]

    world.writes.clear()
    known.poll()
    assert world.writes == [] and len(corrected(known)) == 1


def test_the_date_of_an_american_site(world, known):
    world.locale = "en-US"
    edit(world, birthDate="1990-01-02")
    known.poll()
    assert in_openelis(world)[2] == "1990-01-02"


def test_a_name_that_no_date_announces(world, known):
    """OpenMRS does not move a patient whose name alone changed among the latest."""
    world.recent = []
    edit(world, family="Benali")
    known.poll()
    assert in_openelis(world)[1] == "Unknown"
    world.registry = [world.patient]
    known.poll()
    assert in_openelis(world)[1] == "Benali"


def test_a_site_that_is_upgraded(world, known):
    """OpenELIS had exchanged the day and the month (DEF-114), and the hub kept no digest."""
    known.run(lambda: known.worker._redis.delete("hub:patient-identity"))
    world.oe_patients[-1]["birthDate"] = "1985-05-03"
    known.poll()
    assert in_openelis(world)[2] == "1985-03-05"
    assert rows(known) == [("omrs→oe", "ok")], "Odoo had the right name: nothing to say"

    known.run(lambda: known.worker._redis.delete("hub:patient-identity"))
    world.writes.clear()
    known.poll()
    assert world.writes == [] and len(rows(known)) == 1


@pytest.mark.parametrize("less", [
    {"birthDate": "1985"}, {"birthDate": None}, {"gender": "unknown"}, {"gender": None}])
def test_what_openmrs_does_not_know_erases_nothing(world, known, less):
    edit(world, **less)
    known.poll()
    assert in_openelis(world) == ("Lila", "Unknown", "1985-03-05", "female")
    assert "openelis:page" not in world.writes


def test_a_year_alone_is_still_a_correction(world, known):
    edit(world, birthDate="1962")
    known.poll()
    assert in_openelis(world)[2] == "1962-01-01"


def test_a_shorter_name_is_a_correction_too(world, known):
    edit(world, family="Unk")
    known.poll()
    assert in_openelis(world)[1] == "Unk"


def test_a_correction_waits_for_openelis(world, known):
    world.up["openelis"] = False
    edit(world, family="Benali")
    known.poll()
    edit(world, family="Benaly")
    known.poll()
    assert rows(known, "patient_correction_failed") == [("omrs→oe", "failed")]
    world.up["openelis"] = True
    world.now += 60
    known.poll()
    assert in_openelis(world)[1] == "Benaly"


def test_a_correction_that_openelis_does_not_take_is_not_a_success(world, known):
    world.page_refuses = True
    edit(world, family="Benali")
    known.poll()
    assert rows(known) == [("omrs→odoo", "ok")]
    [failed] = known.rows(event_type="patient_correction_failed")
    assert failed["status"] == "failed" and "did not take" in failed["detail"]
    world.page_refuses = False
    world.now += 20
    known.poll()
    assert in_openelis(world)[1] == "Benali"


def test_a_record_that_the_laboratory_merged_is_left_alone(world, known):
    world.oe_patients[-1]["active"] = False
    edit(world, family="Benali")
    known.poll()
    assert rows(known, "patient_correction_failed") == [("omrs→oe", "not_supported")]
    assert "openelis:page" not in world.writes


def test_without_a_number_no_partner_of_odoo_changes(world, known):
    world.partners[1]["ref"] = ""
    edit(world, identifier=[], family="Benali")
    known.poll()
    assert world.partners[1]["name"] == "Lila Unknown"


def test_the_ris_has_the_correction_before_the_order(world, known):
    world.recent = []
    edit(world, family="Benali")
    world.add_order("ORDER-2", "Chest X-ray", concept_class="Radiology/Imaging Procedure")
    known.poll()
    topics = known.topics()
    assert topics.index("patient.corrected") < topics.index("imaging_order.routed")


# ── DEF-112: every patient of OpenMRS ────────────────────────────────────────

def many(n):
    return [{**LILA, "id": f"P-{i}", "identifier": [{"value": f"M-{i}"}]} for i in range(n)]


def registered(hub):
    return [p["omrs_id"] for topic, p in hub.published if topic == "patient.registered"]


def test_the_patients_that_openmrs_had_before_the_hub(world, start):
    world.recent, world.registry = [], many(250)
    world.orders.clear()
    hub = start()
    for seen in (100, 200, 250):
        hub.poll()
        assert len(registered(hub)) == seen
    world.registry += [{**LILA, "id": "P-new"}]
    for _ in range(3):      # over again from the first one
        hub.poll()
    assert len(registered(hub)) == 251 == len(set(registered(hub)))


def test_a_long_page_goes_on_at_the_next_cycle_with_fresh_copies(world, start, monkeypatch):
    world.recent, world.registry = [], many(10)
    world.orders.clear()
    hub = start()
    monkeypatch.setattr(hub.worker.time, "monotonic", lambda: 4 * len(world.writes))   # 8 s each
    assert hub.poll()["waiting"] == 1, "the next cycle comes at once"
    assert 0 < len(registered(hub)) < 10
    for _ in range(4):
        hub.poll()
    assert registered(hub) == [f"P-{i}" for i in range(10)]
