"""DEF-075 — deactivating a user ends the sessions open in OpenMRS and OpenELIS."""
from __future__ import annotations

import pytest

# as services/admin/routers/identity.py publishes it
EVENT = {"keycloak_id": "kc-1", "username": "alice"}


def deactivate(hub):
    hub.run(hub.consumer._HANDLERS["identity.user-disabled"], EVENT)


def test_both_applications_end_the_sessions(world, start):
    hub = start()
    deactivate(hub)
    assert world.closed == ["openmrs:alice", "openelis:alice"]
    assert {(e["direction"], e["event_type"], e["resource_id"]) for e in hub.rows(status="ok")} == {
        ("hub→omrs", "sessions_closed", "alice"), ("hub→oe", "sessions_closed", "alice")}


def test_an_application_that_does_not_answer_is_tried_again(world, start):
    hub = start()
    world.up["openmrs_write"] = False
    deactivate(hub)
    assert world.closed == ["openelis:alice"]       # the other one does not wait
    assert [(e["direction"], e["event_type"]) for e in hub.rows(status="failed")] == [
        ("hub→omrs", "sessions_not_closed")]

    world.up["openmrs_write"] = True
    world.now += 20
    hub.run(hub.worker.delivery.drain)
    hub.run(hub.worker.delivery.drain)
    assert world.closed == ["openelis:alice", "openmrs:alice"]


@pytest.mark.parametrize("profiles,closed", [
    ("emr", ["openmrs:alice"]), ("laboratory,imaging", ["openelis:alice"]), ("imaging", []), ("", [])])
def test_only_the_installed_applications_are_asked(world, start, monkeypatch, profiles, closed):
    monkeypatch.setenv("OPENHIS_PROFILES", profiles)
    hub = start()
    deactivate(hub)
    assert world.closed == closed
    assert hub.rows(status="failed") == []
