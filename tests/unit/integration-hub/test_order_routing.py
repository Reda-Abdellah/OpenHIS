"""Orders placed in OpenMRS reach the department they are for: the FHIR store of
OpenELIS (DEF-052) or, through the bus, the RIS (DEF-051).

The `world` of conftest.py answers as the real OpenMRS does: 400 to a search by
status or category, no sorting, pages linked by its public address.
"""
import pytest


def lab_rows(hub, **match):
    return hub.rows(resource_type="ServiceRequest", direction="omrs→oe", **match)


def test_a_laboratory_order_reaches_openelis(world, start):
    hub = start()
    hub.poll()
    # The row V&V S2.5 looks for.
    assert [e["resource_id"] for e in lab_rows(hub, status="ok")] == ["ORDER-1"]
    assert ("lab_order.routed", {"omrs_id": "ORDER-1", "oe_id": "ORDER-1"}) in hub.published

    order = world.stored["ORDER-1"]
    assert order["subject"] == {"reference": "Patient/oe-1"}, "the patient as OpenELIS knows it"
    assert {"system": "http://loinc.org", "code": "718-7"} in order["code"]["coding"]
    assert order["requester"] == {"display": "Dr Grey"}
    # OpenELIS has neither the encounter nor the page OpenMRS made of the order. It
    # would look for the order by its number of OpenMRS, and not find it.
    assert not {"encounter", "text", "meta", "identifier"} & set(order)
    assert "priority" not in order


def test_openelis_is_asked_to_import_the_order(world, start):
    """DEF-060: OpenELIS reads the Tasks addressed to the laboratory, not the orders."""
    start().poll()
    task = world.tasks["ORDER-1"]
    assert (task["status"], task["intent"]) == ("requested", "order")
    assert task["basedOn"] == [{"reference": "ServiceRequest/ORDER-1"}]
    assert task["for"] == world.stored["ORDER-1"]["subject"]
    # OpenMRS does not call it so. Without it, the list of OpenELIS shows no test.
    assert task["authoredOn"] == world.orders[0]["meta"]["lastUpdated"]


def test_the_prescriber_is_known_to_openelis(world, start):
    pid = "f9badd80-ab76-11e2-9e96-0800200c9a66"
    name = [{"text": "Meredith Grey", "family": "Grey", "given": ["Meredith"]}]
    world.providers[pid] = {"resourceType": "Practitioner", "id": pid, "active": True, "name": name,
                            "meta": {"versionId": "1"}, "identifier": [{"value": "dr-grey"}]}
    world.orders[0]["requester"]["reference"] = f"Practitioner/{pid}"
    start().poll()
    assert world.practitioners == {
        pid: {"resourceType": "Practitioner", "id": pid, "active": True, "name": name}}
    signed = {"reference": f"Practitioner/{pid}"}
    assert world.stored["ORDER-1"]["requester"] == world.tasks["ORDER-1"]["requester"] == signed


# ── DEF-086: the hospital number ────────────────────────────────────────────

NUMBER = "http://openelis-global.org/pat_subjectNumber"


def numbers(world, link="PAT-1"):
    """Of the OpenELIS patient linked to this one of OpenMRS."""
    [patient] = [p for p in world.oe_patients if any(i["value"] == link for i in p["identifier"])]
    return [i["value"] for i in patient["identifier"] if i["system"] == NUMBER]


def without_number(world):
    """OpenELIS had the patient before the hub gave it the number."""
    world.oe_patients.append({
        "resourceType": "Patient", "id": "oe-1", "meta": {"versionId": "4"}, "gender": "female",
        "identifier": [{"system": "http://openelis-global.org/pat_stNumber", "value": "PAT-1"},
                       {"system": "http://openelis-global.org/pat_nationalId", "value": "N-1"}]})
    return world.oe_patients[-1]


def test_an_order_gives_its_number_to_a_patient_already_in_openelis(world, start):
    before = without_number(world)
    start().poll()
    assert numbers(world) == ["MRN-1"]
    [after] = [p for p in world.oe_patients if p["id"] == "oe-1"]
    assert after == {**before, "identifier": [
        *before["identifier"], {"system": NUMBER, "value": "MRN-1"}]}
    assert set(world.tasks) == {"ORDER-1"}


def test_the_number_that_the_laboratory_typed_is_kept(world, start):
    without_number(world)["identifier"].append({"system": NUMBER, "value": "LAB-7"})
    start().poll()
    assert numbers(world) == ["LAB-7"]
    assert set(world.tasks) == {"ORDER-1"}


def test_a_change_made_by_the_laboratory_meanwhile_is_not_undone(world, start, monkeypatch):
    without_number(world)
    hub = start()
    read = hub.worker.openelis.get_linked_patient

    async def then_changed(openmrs_id):
        patient = await read(openmrs_id)
        world.oe_patients[-1] = {**patient, "gender": "male", "meta": {"versionId": "5"}}
        monkeypatch.setattr(hub.worker.openelis, "get_linked_patient", read)
        return patient
    monkeypatch.setattr(hub.worker.openelis, "get_linked_patient", then_changed)
    hub.poll()
    assert world.tasks == {} and numbers(world) == []
    world.now += 20
    hub.poll()
    assert set(world.tasks) == {"ORDER-1"} and numbers(world) == ["MRN-1"]
    assert [p["gender"] for p in world.oe_patients if p["id"] == "oe-1"] == ["male"]


def test_an_order_that_openelis_rejects_is_reported_once(world, start):
    world.add_order("ORDER-2")
    hub = start()
    hub.poll()
    world.tasks["ORDER-1"]["status"] = "accepted"
    world.tasks["ORDER-2"]["status"] = "rejected"
    for _ in range(2):
        world.now += 60
        hub.poll()
    (row,) = hub.rows(event_type="order_rejected")
    assert (row["resource_id"], row["direction"], row["status"]) == ("ORDER-2", "oe→hub", "failed")
    assert "LOINC" in row["detail"] and "sex" in row["detail"]


def test_an_urgent_order_stays_urgent(world, start):
    world.add_order("ORDER-2", urgency="STAT")
    start().poll()
    assert world.stored["ORDER-2"]["priority"] == "stat"


def test_every_page_is_read(world, start):
    world.page = 1
    world.add_order("ORDER-2")
    world.add_order("ORDER-3")
    hub = start()
    hub.poll()
    assert set(world.stored) == {"ORDER-1", "ORDER-2", "ORDER-3"}
    assert hub.rows(event_type="poll_error") == []


@pytest.mark.parametrize("status", ["completed", "unknown"])
def test_only_active_orders_are_sent(world, start, status):
    world.add_order("ORDER-2", status=status)
    hub = start()
    hub.poll()
    assert set(world.stored) == {"ORDER-1"}
    assert hub.rows(resource_id="ORDER-2") == []


def test_no_order_is_missed_between_two_polls(world, start):
    hub = start()
    hub.poll()
    world.now += 60
    world.add_order("ORDER-2", age=5)
    # Saved by a transaction that was still open during the first poll.
    world.add_order("ORDER-3", age=300)
    hub.poll()
    assert set(world.stored) == {"ORDER-1", "ORDER-2", "ORDER-3"}
    assert world.writes.count("openelis:ServiceRequest") == 3


def test_orders_placed_while_the_hub_was_stopped_are_sent(world, start):
    start().poll()
    world.now += 30 * 86400
    world.add_order("ORDER-2", age=20 * 86400)
    start().poll()
    assert set(world.stored) == {"ORDER-1", "ORDER-2"}


def test_orders_placed_while_openmrs_could_not_be_read_are_sent(world, start):
    hub = start()
    hub.poll()
    world.up["openmrs_read"] = False
    world.add_order("ORDER-2")
    world.now += 86400
    hub.poll()
    world.up["openmrs_read"] = True
    hub.poll()
    assert set(world.stored) == {"ORDER-1", "ORDER-2"}


@pytest.mark.parametrize("name,concept_class,reason", [
    ("Referral for imaging study", "Misc Order", "Misc Order"),
    # OpenMRS gives an ECG the same class as a blood test.
    ("12-lead electrocardiogram", "Test", "LOINC"),
])
def test_an_order_that_is_not_for_the_laboratory_is_reported_once(
        world, start, name, concept_class, reason):
    world.add_order("ORDER-2", name, concept_class, loinc=None)
    start().poll()
    world.now += 60
    hub = start()
    hub.poll()
    assert set(world.stored) == {"ORDER-1"}
    (row,) = hub.rows(resource_id="ORDER-2")
    assert (row["event_type"], row["status"]) == ("order_not_routed", "not_supported")
    assert name in row["detail"] and reason in row["detail"]


def test_an_order_that_cannot_be_read_does_not_hold_back_the_others(world, start):
    details = world.order_details.pop("ORDER-1")
    world.add_order("ORDER-2")
    hub = start()
    hub.poll()
    assert set(world.stored) == {"ORDER-2"}
    assert [e["event_type"] for e in hub.rows(resource_id="ORDER-1")] == ["order_not_routed"]

    world.order_details["ORDER-1"] = details
    world.now += 20
    hub.poll()
    assert set(world.stored) == {"ORDER-1", "ORDER-2"}


def test_an_order_cancelled_before_it_could_be_sent_is_not_sent(world, start):
    world.up["openelis"] = False
    hub = start()
    hub.poll()
    assert [e["status"] for e in lab_rows(hub)] == ["failed"]
    world.orders[0]["status"] = "completed"
    world.up["openelis"] = True
    for _ in range(3):
        world.now += 300
        hub.poll()
    assert world.stored == {}
    assert "no longer active" in lab_rows(hub)[0]["detail"]
    assert len(lab_rows(hub)) == 2, "a refusal is final"


def test_an_order_brings_its_patient_along(world, start):
    """The polls list the latest patients only. This one was registered long ago."""
    world.recent = []
    hub = start()
    hub.poll()
    assert world.writes[:3] == ["openelis:Patient", "odoo:res.partner", "openelis:ServiceRequest"]
    assert world.stored["ORDER-1"]["subject"] == {"reference": "Patient/oe-1"}


def test_an_order_for_a_patient_that_the_store_of_openelis_lost(world, start):
    """DEF-115: the hub had sent the patient, and the order waited for ever."""
    hub = start()
    world.orders = []
    hub.poll()
    [patient] = [p for p in world.oe_patients if p["id"] == "oe-1"]
    world.not_in_store = {patient["id"]}
    world.add_order("ORDER-2", "Haemoglobin", loinc="718-7")
    hub.poll()
    assert world.stored["ORDER-2"]["subject"] == {"reference": "Patient/oe-1"}
    assert len(world.oe_patients) == 2, "nobody is there twice"


def test_routed_orders_are_counted_whenever_they_leave(world, start):
    """Including those that needed a retry, and not those that were only read."""
    world.add_order("ORDER-2", "12-lead electrocardiogram", loinc=None)
    world.up["openelis"] = False
    hub = start()
    assert hub.poll()["orders"] == 0
    world.up["openelis"] = True
    world.now += 20
    hub.poll()
    assert hub.worker.state.orders_synced == 1


# ── imaging ─────────────────────────────────────────────────────────────────

IMAGING = "Radiology/Imaging Procedure"
# What the consumer of the RIS reads (tests/unit/ris/test_bus_consumer.py).
IMAGING_ORDER_FIELDS = {
    "omrs_id", "mrn", "patient_name", "birth_date", "sex", "exam", "priority",
    "scheduled_date", "requesting_physician", "clinical_info"}


def imaging_events(hub):
    return [p for t, p in hub.published if t == "imaging_order.routed"]


def test_an_imaging_order_goes_to_the_ris_only(world, start):
    world.patient = {**world.patient, "gender": "female", "birthDate": "1985-05"}
    world.add_order("ORDER-2", "X-ray, hip", IMAGING, loinc=None, urgency="STAT",
                    laterality="LEFT", clinicalHistory="fall", instructions="PA view")
    hub = start()
    hub.poll()
    (event,) = imaging_events(hub)
    assert set(event) == IMAGING_ORDER_FIELDS
    assert event == {
        "omrs_id": "ORDER-2", "mrn": "MRN-1", "patient_name": "B A",
        "birth_date": "1985-05", "sex": "F", "exam": "X-ray, hip - LEFT",
        "priority": "STAT", "scheduled_date": None, "requesting_physician": "Dr Grey",
        "clinical_info": "fall\nInstructions: PA view"}
    assert set(world.stored) == {"ORDER-1"}
    (row,) = hub.rows(resource_id="ORDER-2")
    assert (row["event_type"], row["direction"], row["status"]) == ("order_routed", "omrs→ris", "ok")
    hub.poll()
    assert len(imaging_events(hub)) == 1


def test_a_scheduled_exam_keeps_its_date(world, start):
    world.add_order("ORDER-2", "CT, chest", IMAGING, urgency="ON_SCHEDULED_DATE",
                    start="2027-01-20T23:00:00+00:00")
    hub = start()
    hub.poll()
    (event,) = imaging_events(hub)
    assert event["scheduled_date"] == "2027-01-20T23:00:00+00:00"
    assert (event["priority"], event["clinical_info"]) == ("ROUTINE", None)


def test_an_imaging_order_is_sent_again_until_the_bus_takes_it(world, start, monkeypatch):
    world.orders.clear()
    world.add_order("ORDER-2", "X-ray, chest", IMAGING, loinc=None)
    hub = start()
    publish = hub.bus.publish

    async def redis_down(*_args, **_kwargs):
        return None
    monkeypatch.setattr(hub.bus, "publish", redis_down)
    hub.poll()
    assert [e["status"] for e in hub.rows(resource_id="ORDER-2")] == ["failed"]
    monkeypatch.setattr(hub.bus, "publish", publish)
    world.now += 20
    hub.poll()
    assert [e["omrs_id"] for e in imaging_events(hub)] == ["ORDER-2"]


def test_imaging_orders_do_not_need_the_laboratory(world, start, monkeypatch):
    """And a laboratory order is not a failure where there is no laboratory."""
    monkeypatch.setenv("OPENHIS_PROFILES", "emr,imaging")
    world.add_order("ORDER-2", "X-ray, chest", IMAGING, loinc=None)
    hub = start()
    hub.poll()
    assert [e["omrs_id"] for e in imaging_events(hub)] == ["ORDER-2"]
    assert hub.rows(resource_id="ORDER-1") == []


def test_a_patient_without_mrn_is_not_guessed(world, start):
    world.patient = {**world.patient, "identifier": []}
    world.add_order("ORDER-2", "X-ray, chest", IMAGING, loinc=None)
    hub = start()
    hub.poll()
    assert imaging_events(hub) == []
    (row,) = hub.rows(resource_id="ORDER-2")
    assert row["status"] == "failed" and "MRN" in row["detail"]


# ── DEF-108: an order that is stopped or changed after it was sent ──────────

def stop(world, order, **new):
    """What OpenMRS records when a clinician stops an order or, with `new`, changes it."""
    world.now += 60
    world.add_order(f"{order}-b", **{"status": "unknown", "age": 5, "replaces": order, **new})


def bus_orders(hub):
    return [(t, p["omrs_id"]) for t, p in hub.published if t.startswith("imaging_order.")]


XRAY = {"name": "X-ray, chest", "concept_class": IMAGING, "loinc": None}


def test_the_ris_is_told_that_an_exam_is_stopped(world, start):
    world.add_order("ORDER-2", **XRAY)
    hub = start()
    hub.poll()
    stop(world, "ORDER-2", **XRAY)
    for _ in range(2):
        hub.poll()
        world.now += 60
    assert bus_orders(hub) == [("imaging_order.routed", "ORDER-2"), ("imaging_order.stopped", "ORDER-2")]
    assert ("imaging_order.stopped", {"omrs_id": "ORDER-2"}) in hub.published
    assert [(e["event_type"], e["status"]) for e in hub.rows(resource_id="ORDER-2")] == [
        ("order_stopped", "ok"), ("order_routed", "ok")]


def test_an_exam_that_is_changed_is_not_there_twice(world, start):
    world.add_order("ORDER-2", **XRAY)
    hub = start()
    hub.poll()
    stop(world, "ORDER-2", **XRAY, status="active", urgency="STAT")
    hub.poll()
    assert bus_orders(hub) == [
        ("imaging_order.routed", "ORDER-2"),
        ("imaging_order.stopped", "ORDER-2"), ("imaging_order.routed", "ORDER-2-b")]


def test_an_exam_stopped_before_it_was_sent_is_not_announced(world, start):
    world.add_order("ORDER-2", **XRAY)
    stop(world, "ORDER-2", **XRAY)
    hub = start()
    hub.poll()
    assert bus_orders(hub) == [] and hub.rows(event_type="order_stopped") == []


def test_the_ris_is_told_later_when_the_bus_is_down(world, start, monkeypatch):
    world.add_order("ORDER-2", **XRAY)
    hub = start()
    hub.poll()
    stop(world, "ORDER-2", **XRAY)
    publish = hub.bus.publish

    async def redis_down(*_args, **_kwargs):
        return None
    monkeypatch.setattr(hub.bus, "publish", redis_down)
    hub.poll()
    monkeypatch.setattr(hub.bus, "publish", publish)
    world.now += 20
    hub.poll()
    assert bus_orders(hub)[-1] == ("imaging_order.stopped", "ORDER-2")


def test_an_order_that_openelis_has_not_read_yet_is_taken_back(world, start):
    hub = start()
    hub.poll()
    stop(world, "ORDER-1")
    hub.poll()
    assert world.tasks["ORDER-1"]["status"] == "cancelled"
    assert [e["status"] for e in hub.rows(event_type="order_stopped")] == ["ok"]


def test_the_audit_log_tells_what_openelis_cannot_take_back(world, start):
    hub = start()
    hub.poll()
    world.tasks["ORDER-1"]["status"] = "accepted"
    stop(world, "ORDER-1", status="active", urgency="STAT")
    for _ in range(2):
        hub.poll()
        world.now += 60
    assert world.tasks["ORDER-1"]["status"] == "accepted"
    assert world.stored["ORDER-1-b"]["priority"] == "stat"
    (row,) = hub.rows(event_type="order_not_stopped")
    assert (row["resource_id"], row["status"]) == ("ORDER-1", "not_supported")
    assert "Haemoglobin" in row["detail"] and "laboratory" in row["detail"]


def test_an_order_is_taken_back_once_openelis_answers(world, start):
    hub = start()
    hub.poll()
    world.up["openelis"] = False
    stop(world, "ORDER-1")
    hub.poll()
    assert world.tasks["ORDER-1"]["status"] == "requested"
    world.up["openelis"] = True
    world.now += 20
    hub.poll()
    assert world.tasks["ORDER-1"]["status"] == "cancelled"


def test_an_order_that_no_department_has_is_not_stopped(world, start):
    ecg = {"name": "12-lead electrocardiogram", "loinc": None}
    world.add_order("ORDER-2", **ecg)
    hub = start()
    hub.poll()
    stop(world, "ORDER-2", **ecg)
    hub.poll()
    assert [e["event_type"] for e in hub.rows(resource_id="ORDER-2")] == ["order_not_routed"]
