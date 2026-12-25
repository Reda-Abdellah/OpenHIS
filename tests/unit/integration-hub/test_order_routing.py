"""DEF-052: a laboratory order placed in OpenMRS reaches the FHIR store of OpenELIS.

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
    # OpenELIS has neither the encounter nor the page OpenMRS made of the order.
    assert not {"encounter", "text", "meta"} & set(order)
    assert "priority" not in order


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
    assert world.writes == ["openelis:Patient", "openmrs:DiagnosticReport"]
    world.now += 20
    hub.poll()
    assert world.stored["ORDER-1"]["subject"] == {"reference": "Patient/oe-1"}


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
