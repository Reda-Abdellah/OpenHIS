"""DEF-055: the other systems know a patient by the MRN of the hospital.

OpenMRS types an identifier with the uuid of its own type, and gives it no
system. The HL7 gateway registers a patient with a generated "OpenMRS ID" and
keeps the MRN of the hospital as "Legacy ID".
"""
import pytest


def identifier(name, type_uuid, value, use):
    """As OpenMRS returns it."""
    return {"id": f"row-{value}", "use": use, "value": value,
            "type": {"coding": [{"code": type_uuid}], "text": name}}


OPENMRS_ID = identifier("OpenMRS ID", "05a29f94-c0ed-11e2-94be-8c13b969e334", "100018D", "official")
LEGACY_ID  = identifier("Legacy ID", "22348099-3873-459e-a32e-d93b17eda533", "HOSP-7", "usual")
ID_CARD    = identifier("ID Card", "b4143563-16cd-4439-b288-f83d61670fc8", "CARD-1", "usual")


@pytest.mark.parametrize("identifiers,mrn", [
    ([OPENMRS_ID], "100018D"),
    # What an HL7 A40 merge then looks for in the MPI is the MRN of the hospital.
    ([OPENMRS_ID, LEGACY_ID], "HOSP-7"),
    ([LEGACY_ID, OPENMRS_ID], "HOSP-7"),
    ([ID_CARD, OPENMRS_ID], "100018D"),
])
def test_every_system_gets_the_same_mrn(world, start, identifiers, mrn):
    world.patient = {**world.patient, "identifier": identifiers}
    created = []

    def odoo(_db, _uid, _pw, _model, method, args, *_):
        if method == "search":
            assert args[0][0] == ["ref", "=", mrn]
            return []
        # Odoo refuses the whole record for one field it does not have (DEF-065).
        assert set(args[0]) <= {"name", "ref", "is_company"}
        created.append(args[0]["ref"])
        return 7
    world.execute_kw = odoo
    hub = start()
    hub.poll()
    sent = {topic: payload["mrn"] for topic, payload in hub.published if "mrn" in payload}
    assert sent == dict.fromkeys(
        ["patient.registered", "odoo.patient.synced", "patient.corrected"], mrn)
    assert created == [mrn]
