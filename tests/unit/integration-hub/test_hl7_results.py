"""DEF-044 — results received as HL7 ORU^R01 reach OpenMRS unchanged, once each,
or are recorded as failed.

The events are built by the parser of the hl7 service. OpenMRS is played by a
stand-in with the rules of its fhir2 module that matter here: any status but
three becomes "final", the unit sent is ignored and the one of the concept is
shown, and a value must have the datatype of its concept.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import sqlite3
from pathlib import Path

import httpx
import pytest

HL7_PARSER = Path(__file__).parents[3] / "services" / "hl7" / "parser.py"

HEADER = [r"MSH|^~\&|LAB|SITE|OPENHIS|SITE|20261225101500||ORU^R01|C1|P|2.5",
          "PID|1||MRN-1^^^SITE^MR||TESTNAME^Awa||19900201|F",
          "OBR|1|ORD-1|FIL-1|58410-2^Blood panel^LN|||20261225090000+0100"]
HB      = "OBX|1|NM|718-7^Haemoglobin^LN||7.9|g/dL|12.0-16.0|LL|||F|||20261225093000+0100"
K       = "OBX|2|NM|2823-3^Potassium^LN||4.1|mmol/L|3.5-5.1|N|||F"
STOOL   = "OBX|3|TX|10701-1^Stool microscopy^LN||No ova seen||||||F"
UNKNOWN = "OBX|4|NM|GLU^Glucose^L||92|mg/dL||N|||F"


def event(*obx: str, message_id: int = 12, header: list[str] = HEADER) -> dict:
    """The observation.received event the hl7 service publishes for these OBX."""
    spec = importlib.util.spec_from_file_location("hl7_parser_under_test", HL7_PARSER)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    parsed = parser.parse("\r".join([*header, *obx]))
    return {"source": "hl7", "message_id": message_id,
            **{k: parsed[k] for k in ("control_id", "sending_app", "mrn", "lastname",
                                      "firstname", "sex", "orders")},
            "birthdate": "1990-02-01"}


def concept(n: int, datatype: str, units: str | None = None, mapped: str = "SAME-AS") -> dict:
    return {"uuid": f"{n}".ljust(36, "A"), "units": units, "datatype": {"name": datatype},
            "mapped": mapped}


class Openmrs:
    def __init__(self, router):
        self.patients = {"MRN-1": ["pat-uuid-1"]}
        self.identity = {"name": [{"family": "Testname", "given": ["Awa"]}], "birthDate": "1990-02-01"}
        # As in the CIEL dictionary shipped with OpenMRS.
        self.concepts = {
            ("LOINC", "718-7"):   [concept(21, "Numeric", "g/dL")],
            ("LOINC", "2823-3"):  [concept(1133, "Numeric", "mmol/L")],
            ("LOINC", "26464-8"): [concept(678, "Numeric", "10^3/uL")],
            ("LOINC", "14682-9"): [concept(790, "Numeric", "umol/L")],
            ("LOINC", "2756-5"):  [concept(161439, "Numeric", "")],
            ("LOINC", "10701-1"): [concept(161447, "Text")],
            ("LOINC", "51587-4"): [concept(32, "Coded")],
        }
        self.stored: list[dict] = []
        self.sent: list[dict] = []
        self.down = False
        self.lost_answers = 0
        self.refuse_value = None
        router.route(host="openmrs-hub-test").mock(side_effect=self.answer)

    def answer(self, req):
        if self.down:
            return httpx.Response(503)
        if req.url.path == "/openmrs/ws/rest/v1/concept":
            if req.headers["accept"] != "application/json":
                return httpx.Response(406)
            key = (req.url.params["source"], req.url.params["code"])
            assert "conceptMapType" in req.url.params["v"]
            return httpx.Response(200, json={"results": [
                {**c, "mappings": [
                    {"conceptMapType": {"name": "NARROWER-THAN"},
                     "conceptReferenceTerm": {"code": "another code"}},
                    {"conceptMapType": {"name": c["mapped"]},
                     "conceptReferenceTerm": {"code": key[1]}}]}
                for c in self.concepts.get(key, [])]})
        kind = req.url.path.removeprefix("/openmrs/ws/fhir2/R4/")
        if (req.method, kind) == ("GET", "Observation"):
            asked = req.url.params
            return httpx.Response(200, json={"entry": [
                {"resource": o["resource"]} for o in self.stored
                if (o["patient"], o["concept"], o["resource"]["effectiveDateTime"])
                == (f"Patient/{asked['patient']}", asked["code"], asked["date"])]})
        if req.method == "GET":
            found = self.patients.get(req.url.params.get("identifier"), []) if kind == "Patient" else []
            return httpx.Response(200, json={"entry": [
                {"resource": {"resourceType": "Patient", "id": i, **self.identity}} for i in found]})
        assert (req.method, kind) == ("POST", "Observation")
        return self._create(json.loads(req.content))

    def _create(self, obs):
        self.sent.append(obs)
        coding = obs["code"]["coding"][0]
        known = {c["uuid"]: c for cs in self.concepts.values() for c in cs}
        held = known.get(coding["code"]) if "system" not in coding else None
        value = obs["valueQuantity"]["value"] if "valueQuantity" in obs else obs["valueString"]
        expected = {"Numeric": "valueQuantity", "Text": "valueString"}
        if (not held or expected.get(held["datatype"]["name"]) not in obs
                or value == self.refuse_value):
            return httpx.Response(422)
        if not obs.get("effectiveDateTime"):
            return httpx.Response(500)
        shown = {"id": f"omrs-{len(self.stored) + 1}", "patient": obs["subject"]["reference"],
                 "concept": held["uuid"], "value": value, "unit": held["units"],
                 "status": obs["status"] if obs["status"] in ("preliminary", "amended") else "final",
                 "flag": [i.get("coding", [{}])[0].get("code") for i in obs.get("interpretation", [])][:1]}
        self.stored.append({**shown, "resource": {**obs, "id": shown["id"], "status": shown["status"]}})
        if self.lost_answers:
            self.lost_answers -= 1
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(201, json={"id": shown["id"]})

    def values(self):
        return [o["value"] for o in self.stored]


@pytest.fixture
def openmrs(world, keycloak):
    world.results.clear()      # those of OpenELIS go to OpenMRS too
    return Openmrs(keycloak)


@pytest.fixture
def hub(openmrs, start):
    return start()


def consume(hub, *events):
    """What the bus consumer does with each entry; returning acknowledges it."""
    for e in events:
        hub.run(hub.consumer._HANDLERS["observation.received"], e)


def poll(hub, world, later: float = 0):
    world.now += later
    hub.run(hub.worker.delivery.drain)


def file(hub, world, *obx):
    consume(hub, event(*obx))
    poll(hub, world)


def test_each_result_is_filed_under_the_patient(hub, openmrs, world):
    consume(hub, event(HB, K, STOOL))
    hub.poll()
    assert [(o["patient"], o["value"], o["unit"], o["status"], o["flag"]) for o in openmrs.stored] == [
        ("Patient/pat-uuid-1", 7.9, "g/dL", "final", ["LL"]),
        ("Patient/pat-uuid-1", 4.1, "mmol/L", "final", ["N"]),
        ("Patient/pat-uuid-1", "No ova seen", None, "final", [])]
    assert len(hub.rows(event_type="fhir_pushed", direction="hub→omrs", status="ok",
                        resource_type="Observation")) == 3
    synced = [p for t, p in hub.published if t == "observation.synced"]
    assert synced[0] == {"message_id": 12, "omrs_id": "omrs-1"}
    assert len(synced) == 3


def test_the_resource_keeps_what_the_laboratory_sent(hub, openmrs, world):
    file(hub, world, HB)
    (obs,) = openmrs.sent
    assert obs == {
        "resourceType": "Observation",
        "status": "final",
        "code": {"coding": [{"code": "21".ljust(36, "A")},
                            {"system": "http://loinc.org", "code": "718-7", "display": "Haemoglobin"}],
                 "text": "Haemoglobin"},
        "subject": {"reference": "Patient/pat-uuid-1"},
        "effectiveDateTime": "2026-12-25T09:30:00+01:00",
        "valueQuantity": {"value": 7.9, "unit": "g/dL"},
        "interpretation": [{"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
            "code": "LL"}], "text": "LL"}],
        "referenceRange": [{"text": "12.0-16.0"}],
    }


def test_a_repeated_event_is_filed_once(hub, openmrs, world, start):
    consume(hub, event(HB, K), event(HB, K))
    poll(hub, world)
    consume(hub, event(HB, K))
    poll(hub, world, 600)
    restarted = start()
    consume(restarted, event(HB, K))
    poll(restarted, world)
    assert openmrs.values() == [7.9, 4.1]


def test_a_result_whose_answer_was_lost_is_not_filed_twice(hub, openmrs, world):
    """DEF-102: OpenMRS has it, and the hub was cut off before it knew."""
    openmrs.lost_answers = 2
    file(hub, world, HB, STOOL)
    assert len(hub.rows(event_type="fhir_push_failed")) == 2
    poll(hub, world, later=60)
    assert openmrs.values() == [7.9, "No ova seen"]
    assert len(hub.rows(event_type="retry_ok")) == 2


def test_another_result_of_the_same_time_is_filed(hub, openmrs, world):
    file(hub, world, HB)
    file(hub, world, HB.replace("|7.9|", "|8.4|"))                      # corrected
    file(hub, world, HB.replace("||||F|", "||||P|").replace("|||F|", "|||P|"))   # preliminary
    assert openmrs.values() == [7.9, 8.4, 7.9]


def test_same_message_id_with_other_content_is_not_taken_for_a_repeat(hub, openmrs, world):
    """The ids of the hl7 service start again at 1 if its database is lost."""
    consume(hub, event(HB), event(K))
    poll(hub, world)
    assert openmrs.values() == [7.9, 4.1]


def test_an_acknowledged_result_survives_an_outage_and_a_restart(hub, openmrs, world, start):
    openmrs.down = True
    consume(hub, event(HB, K))
    poll(hub, world)
    assert openmrs.stored == []
    assert len(hub.rows(event_type="fhir_push_failed", status="failed")) == 2
    openmrs.down = False
    poll(start(), world, 20)
    assert openmrs.values() == [7.9, 4.1]


def test_an_event_that_cannot_be_stored_is_not_acknowledged(hub, openmrs, world, monkeypatch):
    queue = hub.worker.retry_queue
    monkeypatch.setattr(queue, "AUDIT_DB_PATH", "/nonexistent/hub.db")
    with pytest.raises(sqlite3.OperationalError):
        consume(hub, event(HB))


def test_a_message_is_stored_whole_or_not_at_all(hub, openmrs, world):
    """A crash half-way must not make the redelivery look like a repeat."""
    async def cut_short():
        with pytest.raises(TypeError):
            await hub.worker.retry_queue.put_message(
                "m", "hl7-result", {"m/1": {}, "m/2": {"not": {"serialisable"}}}, world.now)
        return await hub.worker.retry_queue.put_message("m", "hl7-result", {"m/1": {}}, world.now)
    assert hub.run(cut_short) is True


def test_a_refused_result_does_not_block_or_repeat_the_others(hub, openmrs, world):
    openmrs.refuse_value = 7.9
    file(hub, world, HB, UNKNOWN, K)
    assert openmrs.values() == [4.1]
    failed = {r["resource_id"].rpartition("/")[2]: r["detail"] for r in hub.rows(status="failed")}
    assert failed["1"].startswith("RuntimeError: code 718-7 (LN): HTTP 422 from POST")
    assert "no concept for code GLU (L)" in failed["2"]
    assert set(failed) == {"1", "2"}

    openmrs.refuse_value = None
    openmrs.concepts["L", "GLU"] = [concept(887, "Numeric", "mg/dl")]   # mapped by the site
    poll(hub, world, 20)
    poll(hub, world, 600)
    assert openmrs.values() == [4.1, 7.9, 92]


@pytest.mark.parametrize("found", [[], ["pat-uuid-1", "pat-uuid-2"]])
def test_no_result_is_filed_without_a_certain_patient(hub, openmrs, world, found):
    openmrs.patients["MRN-1"] = found
    file(hub, world, HB)
    assert openmrs.sent == []
    (row,) = hub.rows(event_type="fhir_push_failed", status="failed")
    assert "patient" in row["detail"]
    openmrs.patients["MRN-1"] = ["pat-uuid-1"]
    poll(hub, world, 20)
    assert openmrs.values() == [7.9]


# ── values ──────────────────────────────────────────────────────────────────

def test_a_result_in_another_unit_is_refused(hub, openmrs, world):
    """OpenMRS would show 79 g/dL."""
    file(hub, world, HB.replace("|7.9|g/dL|", "|79|g/L|"))
    assert openmrs.sent == []
    (row,) = hub.rows(event_type="fhir_push_failed")
    assert "OpenMRS holds code 718-7 (LN) in g/dL, this result is in g/L" in row["detail"]


@pytest.mark.parametrize("obx,accepted", [
    (HB.replace("g/dL", "g/dl"), True),
    ("OBX|1|NM|26464-8^WBC^LN||6.2|10*3/uL||N|||F", True),
    ("OBX|1|NM|26464-8^WBC^LN||6.2|10\\S\\3/uL||N|||F", True),
    ("OBX|1|NM|14682-9^Creatinine^LN||80|\u00b5mol/l||N|||F", True),
    ("OBX|1|NM|14682-9^Creatinine^LN||80|\u03bcmol/L||N|||F", True),
    ("OBX|1|NM|14682-9^Creatinine^LN||80|mmol/L||N|||F", False),
    ("OBX|1|NM|26464-8^WBC^LN||6200|/uL||N|||F", False),
    ("OBX|1|NM|2823-3^Potassium^LN||4.1|||N|||F", False),
    ("OBX|1|NM|2756-5^Urine pH^LN||6.5|||N|||F", True),
])
def test_only_the_spelling_of_a_unit_may_differ(hub, openmrs, world, obx, accepted):
    file(hub, world, obx)
    assert len(openmrs.stored) == accepted


@pytest.mark.parametrize("vtype,value,expected", [
    ("NM", "138", 138), ("NM", "-0.5", -0.5), ("NM", "+1.20", 1.2), ("NM", ".5", 0.5),
    ("SN", "^182", 182), ("SN", "=^182", 182), ("SN", "182", 182),
])
def test_plain_numbers_are_quantities(hub, openmrs, world, vtype, value, expected):
    file(hub, world, f"OBX|1|{vtype}|718-7^Haemoglobin^LN||{value}|g/dL||N|||F")
    assert openmrs.values() == [expected]


@pytest.mark.parametrize("vtype,value,expected", [
    ("NM", "7,9", "7,9"), ("NM", "haemolysed", "haemolysed"), ("NM", "nan", "nan"),
    ("NM", "1_0", "1_0"), ("NM", "1e3", "1e3"), ("NM", "5~6", "5~6"),
    ("SN", "<^10", "<10"), ("SN", "^1^:^128", "1:128"), ("SN", "^2^-^3", "2-3"),
    ("ST", "12", "12"), ("TX", "a\\F\\b", "a|b"),
    ("CWE", "260373001^Detected^SCT", "260373001^Detected^SCT"),
])
def test_any_other_value_stays_text(hub, openmrs, world, vtype, value, expected):
    file(hub, world, f"OBX|1|{vtype}|10701-1^Stool microscopy^LN||{value}||||||F")
    assert openmrs.values() == [expected]
    assert "valueQuantity" not in openmrs.sent[0]


def test_a_text_is_not_forced_into_a_numeric_or_coded_concept(hub, openmrs, world):
    file(hub, world, HB.replace("|7.9|", "|haemolysed|"),
         "OBX|2|CWE|51587-4^Malaria smear^LN||POS^Positive^L||||||F")
    assert openmrs.sent == []
    details = " ".join(r["detail"] for r in hub.rows(status="failed"))
    assert "OpenMRS takes Numeric values for code 718-7 (LN), this result is Text" in details
    assert "OpenMRS takes Coded values for code 51587-4 (LN), this result is Text" in details


def test_a_result_is_not_filed_under_a_more_specific_concept(hub, openmrs, world):
    """The record would say more than the laboratory did."""
    openmrs.concepts["LOINC", "718-7"] = [concept(99, "Numeric", "g/dL", "NARROWER-THAN")]
    file(hub, world, HB)
    assert openmrs.sent == []
    (row,) = hub.rows(event_type="fhir_push_failed", status="failed")
    assert "OpenMRS only has a more specific concept for code 718-7 (LN)" in row["detail"]
    openmrs.concepts["LOINC", "718-7"].append(concept(21, "Numeric", "g/dL", "BROADER-THAN"))
    poll(hub, world, 20)
    assert [o["concept"] for o in openmrs.stored] == ["21".ljust(36, "A")]


def test_a_code_shared_by_several_concepts_is_not_guessed(hub, openmrs, world):
    openmrs.concepts["LOINC", "718-7"].append(concept(99, "Numeric", "g/dL"))
    file(hub, world, HB)
    assert openmrs.sent == []
    # The unit and the datatype may be enough to tell them apart.
    openmrs.concepts["LOINC", "718-7"][1:] = [concept(99, "Numeric", "mmol/L"), concept(98, "Coded")]
    poll(hub, world, 20)
    assert [o["concept"] for o in openmrs.stored] == ["21".ljust(36, "A")]


# ── status, flag, date ──────────────────────────────────────────────────────

@pytest.mark.parametrize("obx_status,shown", [
    ("F", "final"), ("P", "preliminary"), ("R", "preliminary"), ("S", "preliminary"),
    ("C", "amended")])
def test_the_status_shown_by_openmrs_is_the_one_sent(hub, openmrs, world, obx_status, shown):
    file(hub, world, K.replace("|N|||F", f"|N|||{obx_status}"))
    assert [o["status"] for o in openmrs.stored] == [shown]


@pytest.mark.parametrize("obx_status", ["D", "W", "X", "I", "N", "O", "U", ""])
def test_what_is_not_a_result_is_never_filed_as_one(hub, openmrs, world, obx_status):
    file(hub, world, K.replace("|N|||F", f"|N|||{obx_status}"))
    assert openmrs.sent == []
    (row,) = hub.rows(event_type="fhir_push_failed", status="failed")
    assert "OBX-11" in row["detail"]
    assert ("Withdrawn" in row["detail"]) == (obx_status in ("D", "W"))


def test_repeated_and_unknown_flags_are_kept(hub, openmrs, world):
    file(hub, world, K.replace("|N|||F", "|H~A~local|||F"))
    assert [i["text"] for i in openmrs.sent[0]["interpretation"]] == ["H", "A", "local"]
    assert "coding" not in openmrs.sent[0]["interpretation"][2]


@pytest.mark.parametrize("obx14,expected", [
    ("20261225", "2026-12-25"),
    ("20261225093015.123-0500", "2026-12-25T09:30:15-05:00"),
    ("202612250930+0000", "2026-12-25T09:30:00+00:00"),
    ("", "2026-12-25T09:00:00+01:00"),     # OBR-7
])
def test_observation_date(hub, openmrs, world, obx14, expected):
    file(hub, world, f"{K}|||{obx14}")
    assert openmrs.sent[0]["effectiveDateTime"] == expected


def test_a_date_without_offset_is_local_time(hub, openmrs, world, monkeypatch):
    import time
    monkeypatch.setenv("TZ", "Africa/Algiers")
    time.tzset()
    try:
        file(hub, world, f"{K}|||20261225093000")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert openmrs.sent[0]["effectiveDateTime"] == "2026-12-25T09:30:00+01:00"


@pytest.mark.parametrize("obx14,obr7", [
    ("", ""), ("20261399", ""), ("202612", ""), ("202612251", ""), ("20261225103", ""),
    ("yesterday", "20261225")])
def test_a_missing_or_invalid_date_is_not_invented(hub, openmrs, world, obx14, obr7):
    header = [*HEADER[:2], f"OBR|1|ORD-1|FIL-1|58410-2^Blood panel^LN|||{obr7}"]
    consume(hub, event(f"{K}|||{obx14}", header=header))
    poll(hub, world)
    assert openmrs.sent == []
    assert "OBX-14" in hub.rows(event_type="fhir_push_failed")[0]["detail"]


def test_an_empty_value_is_not_filed(hub, openmrs, world):
    file(hub, world, HB.replace("|7.9|", "||"))
    assert openmrs.sent == []
    assert "OBX-5" in hub.rows(event_type="fhir_push_failed")[0]["detail"]


# ── privacy, contract ───────────────────────────────────────────────────────

def test_no_name_mrn_or_value_in_logs_and_audit(hub, openmrs, world, caplog):
    caplog.set_level("DEBUG", logger="hub")
    caplog.set_level("INFO", logger="httpx")
    openmrs.patients["MRN-1"] = []
    file(hub, world, HB)
    openmrs.patients["MRN-1"] = ["pat-uuid-1"]
    openmrs.refuse_value = 7.9
    poll(hub, world, 20)
    # Without "ts": the microseconds of a date can contain "7.9".
    rows = [{k: v for k, v in row.items() if k != "ts"} for row in hub.rows()]
    # As the service writes them: without what follows the "?" of an address (DEF-131).
    [service] = [h for h in logging.getLogger().handlers if type(h) is logging.StreamHandler]
    text = "\n".join(map(service.format, caplog.records)) + json.dumps(rows, ensure_ascii=False)
    assert "718-7" in text and "/Patient" in text
    for secret in ("TESTNAME", "Awa", "MRN-1", "7.9", "1990"):
        assert secret not in text


def test_manifest_declares_the_events(hub):
    manifest = json.loads((HL7_PARSER.parents[1] / "integration-hub" / "openhis.service.json").read_text())
    assert set(manifest["bus"]["subscribes"]) == set(hub.consumer._HANDLERS)
    assert "observation.synced" in manifest["bus"]["publishes"]


def test_a_result_with_the_number_of_someone_else_is_not_filed(hub, openmrs, world):
    """DEF-117: MRN-1 is Paul Durand in OpenMRS, and Awa Testname in the message."""
    ours, openmrs.identity = openmrs.identity, {
        "name": [{"family": "Durand", "given": ["Paul"]}], "birthDate": "1950-01-01"}
    file(hub, world, HB)
    assert openmrs.stored == []
    [row] = hub.rows(event_type="fhir_push_failed", status="failed")
    assert "another patient" in row["detail"] and "MRN-1" not in row["detail"]
    openmrs.identity = ours             # the number is corrected in OpenMRS
    poll(hub, world, 600)
    assert openmrs.values() == [7.9]


def test_a_result_left_in_the_queue_by_the_version_before(hub, openmrs, world):
    """It does not say who the patient is."""
    [obx] = event(HB)["orders"][0]["observations"]
    old = {"id": "12/1", "message_id": 12, "mrn": "MRN-1", "obx": obx, "observed_at": "20261225"}
    hub.run(hub.worker.retry_queue.put_message, "12", "hl7-result", {"12/1": old}, world.now)
    poll(hub, world)
    assert openmrs.values() == [7.9]


def test_what_the_gateway_left_out_is_in_the_audit_log(hub, world, openmrs):
    consume(hub, {**event(HB), "left_out": "1 comment(s) (NTE)"})
    [row] = hub.rows(event_type="event_received")
    assert row["detail"] == "1 results; not in OpenMRS: 1 comment(s) (NTE)"
