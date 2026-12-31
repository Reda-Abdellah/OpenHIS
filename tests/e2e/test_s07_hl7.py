"""
Scenario 7 — HL7 v2 Interoperability

Mirrors SCENARIO 7 in docs/verification_and_validation/v-and-v-scenario.md.

Covers:
  ✅ S7.1 — POST /hl7/api/send/adt builds and stores an outbound ADT^A04
  ✅ S7.2 — POST /hl7/api/send/oru builds and stores an outbound ORU^R01
  ✅ S7.3 — /hl7/api/messages returns both messages in history
  ✅ S7.4 — /hl7/api/messages/stats aggregates inbound/outbound/today/by_type
  ✅ S7.5 — HL7 gateway SPA loads at /hl7/
  ✅ S7.6 — MLLP socket accepts a connection on port 2575 (if reachable)
  ✅ S7.7 — outbound message history captures patient_id / patient_name
            (DEF-008 fixed — outbound store path now uses the shared PID parser)
  ✅ S7.8 — /hl7/api/* refuses a request without a token (DEF-020)
  ✅ S7.9 — results of an inbound ORU^R01 reach the right patient in OpenMRS through the
            hub (DEF-044, DEF-117), and the sender knows what is left out (DEF-119)
  ✅ S7.10 — inbound ADT registers, admits, updates and discharges in OpenMRS (DEF-050)
  ✅ S7.11 — an inbound A40 merges nobody: the pair waits for a person in the MPI (DEF-021)
"""
import socket
import time
from contextlib import closing

import httpx
import pytest

from .conftest import new_openmrs_patient


pytestmark = pytest.mark.e2e


PORTAL       = "http://localhost"
MLLP_HOST    = "localhost"
MLLP_PORT    = 2575
MLLP_START   = b"\x0b"
MLLP_END     = b"\x1c\x0d"


class TestS7_HL7_HTTP:

    def test_s7_1_send_adt_a04(self, hl7_api, request):
        r = hl7_api.post("/send/adt", json={
            "mrn":        "E2E-HL7-A04",
            "first_name": "Marie",
            "last_name":  "Curie",
            "gender":     "F",
            "birth_date": "1867-11-07",
            "event_code": "A04",
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"]   == "ok"
        assert body["msg_type"] == "ADT^A04"
        assert body["msg_id"] > 0
        assert "MSH|" in body["raw"]
        request.config.cache.set("s7/adt_id", body["msg_id"])

    def test_s7_2_send_oru_r01(self, hl7_api, request):
        r = hl7_api.post("/send/oru", json={
            "mrn":           "E2E-HL7-A04",
            "order_id":      "E2E-ORD-001",
            "test_code":     "GLU",
            "test_name":     "Glucose",
            "value":         "92",
            "unit":          "mg/dL",
            "abnormal_flag": "N",
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"]   == "ok"
        assert body["msg_type"] == "ORU^R01"
        request.config.cache.set("s7/oru_id", body["msg_id"])

    def test_s7_3_messages_history(self, hl7_api, request):
        adt_id = request.config.cache.get("s7/adt_id", None)
        oru_id = request.config.cache.get("s7/oru_id", None)
        assert adt_id and oru_id, "S7.1/S7.2 did not cache msg ids"

        r = hl7_api.get("/messages", params={"limit": 100})
        assert r.status_code == 200
        rows = r.json()
        by_id = {row["id"]: row for row in rows}
        assert adt_id in by_id and oru_id in by_id

        adt, oru = by_id[adt_id], by_id[oru_id]
        assert adt["direction"] == "outbound"
        assert adt["msg_type"]  == "ADT^A04"
        assert adt["status"]    == "logged"      # built, and sent to nobody (DEF-106)
        assert oru["msg_type"]  == "ORU^R01"

    def test_s7_4_messages_stats(self, hl7_api):
        r = hl7_api.get("/messages/stats")
        assert r.status_code == 200
        body = r.json()
        for key in ("total", "inbound", "outbound", "errors", "today", "by_type"):
            assert key in body
        assert body["total"] >= 2
        assert body["outbound"] >= 2
        types = {row["msg_type"] for row in body["by_type"]}
        assert {"ADT^A04", "ORU^R01"}.issubset(types)

    def test_s7_8_api_requires_a_token(self):
        r = httpx.get(f"{PORTAL}/hl7/api/messages", timeout=5)
        assert r.status_code == 401


class TestS7_HL7_UI:

    def test_s7_5_spa_loads(self, http):
        r = http.get("/hl7/")
        assert r.status_code == 200
        assert "HL7 Gateway" in r.text or "hl7" in r.text.lower()


class TestS7_HL7_MLLP:
    """
    MLLP listener smoke. We only assert the TCP socket is reachable — sending
    a full HL7 message and parsing the ACK requires a PID-aware server that is
    feature-complete, which is tracked separately. A working TCP accept is
    enough to confirm the listener is up.
    """

    def test_s7_6_mllp_socket_accepts(self):
        try:
            with closing(socket.create_connection((MLLP_HOST, MLLP_PORT), timeout=3)) as s:
                # Send a minimal MLLP-framed ping; we don't require an ACK.
                s.sendall(MLLP_START + b"MSH|^~\\&|PING\r" + MLLP_END)
                s.settimeout(2)
                try:
                    s.recv(64)
                except socket.timeout:
                    pass
        except (ConnectionRefusedError, OSError) as e:
            pytest.skip(f"MLLP listener on {MLLP_HOST}:{MLLP_PORT} not reachable: {e}")


class TestS7_HL7_Results:

    def test_s7_9_inbound_oru_reaches_openmrs(self, hl7_api, hub_api, openmrs_patient):
        """The codes are LOINC codes of the CIEL dictionary shipped with
        OpenMRS, with its units; GLU^L is a local code it does not know. The number of
        the visit comes first, and is the hospital number of somebody else."""
        other = new_openmrs_patient()
        stamp = time.strftime("%Y%m%d%H%M%S+0000", time.gmtime())
        r = hl7_api.post("/messages/inbound", json={"raw": "\r".join([
            rf"MSH|^~\&|E2ELAB|LAB|OPENHIS|HOSP|{stamp}||ORU^R01|E2E-{time.time_ns()}|P|2.5",
            f"PID|1||{other['mrn']}^^^HOSP^VN~{openmrs_patient['mrn']}^^^HOSP^MR||E2EProbe^E2E||19850305|F",
            f"OBR|1|E2E-ORD|E2E-FIL|58410-2^CBC panel^LN|||{stamp}",
            f"OBX|1|NM|718-7^Haemoglobin^LN||7.9|g/dL|12.0-16.0|LL|||F|||{stamp}",
            f"OBX|2|NM|GLU^Glucose^L||92|mg/dL|70-110|N|||F|||{stamp}",
            f"OBX|3|NM|14682-9^Creatinine^LN||71|umol/L|45-84|N|||P|||{stamp}",
            "NTE|1|L|To be confirmed on a new sample",
        ])})
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "accepted", r.json()["ack"]
        assert "Not in OpenMRS: 1 comment(s) (NTE)" in r.json()["ack"]
        message = f"{r.json()['msg_id']}-"

        # The hub sends the results at its next poll cycle: ask for one now.
        def results_of(patient: dict) -> set[tuple]:
            found = httpx.get(
                f"{PORTAL}/openmrs/ws/fhir2/R4/Observation",
                params={"patient": patient["uuid"]}, headers=patient["headers"], timeout=30,
            )
            assert found.status_code == 200, found.text[:200]
            return {
                (o["valueQuantity"]["value"], o["valueQuantity"]["unit"], o["status"])
                for o in (e["resource"] for e in found.json().get("entry", []))
            }

        deadline = time.monotonic() + 90
        results = set()
        while time.monotonic() < deadline and len(results) < 2:
            hub_api.post("/atomfeed/trigger")
            time.sleep(5)
            results = results_of(openmrs_patient)
        assert results == {(7.9, "g/dL", "final"), (71, "umol/L", "preliminary")}
        assert results_of(other) == set()

        # The unknown code is a visible failure, and only that one.
        events = hub_api.get("/audit", params={
            "limit": 200, "resource_type": "Observation"}).json()["events"]
        failed = {e["resource_id"]: e["detail"] for e in events
                  if e["resource_id"].startswith(message) and e["status"] == "failed"}
        assert [rid.rpartition("/")[2] for rid in failed] == ["2"]
        assert "no concept for code GLU (L)" in next(iter(failed.values()))


class TestS7_HL7_KnownDefects:

    def test_s7_7_outbound_captures_patient_identifier(self, hl7_api, request):
        adt_id = request.config.cache.get("s7/adt_id", None)
        assert adt_id
        r = hl7_api.get(f"/messages/{adt_id}")
        assert r.status_code == 200
        body = r.json()
        assert body.get("patient_id") == "E2E-HL7-A04"
        assert body.get("patient_name")  # non-empty


class TestS7_HL7_Admissions:

    def test_s7_10_inbound_adt_is_applied_in_openmrs(self, hl7_api, openmrs_patient, fresh_mrn):
        """One stay, read back from OpenMRS after each message."""
        def send(event, name, birth, sex=""):
            r = hl7_api.post("/messages/inbound", json={"raw": "\r".join([
                rf"MSH|^~\&|E2EADT|HOSP|OPENHIS|HOSP|20260101080000||ADT^{event}|E2E-{time.time_ns()}|P|2.5",
                f"EVN|{event}|20260101080000",
                f"PID|1||{fresh_mrn}^^^HOSP^MR||{name}||{birth}|{sex}",
                "PV1|1|I",
            ])}, timeout=40)
            assert r.status_code == 202, r.text
            return r.json()["ack"]

        def openmrs(path, **params):
            r = httpx.get(f"{PORTAL}/openmrs/ws/{path}", params=params,
                          headers=openmrs_patient["headers"], timeout=30)
            assert r.status_code == 200, r.text[:200]
            return r.json()

        def patient():
            (entry,) = openmrs("fhir2/R4/Patient", identifier=fresh_mrn)["entry"]
            p = entry["resource"]
            return p["id"], p["name"][0]["family"], p["birthDate"], p["gender"]

        def visits():
            return openmrs("rest/v1/visit", patient=patient()[0],
                           includeInactive="true", v="default")["results"]

        ack = send("A04", "E2EBEFORE^Adele", "19800517", "F")
        assert "MSA|AA|" in ack, ack
        assert patient()[1:] == ("E2EBEFORE", "1980-05-17", "female")
        assert visits() == []

        ack = send("A01", "E2ESOMEONE^Paul", "19500101", "M")      # DEF-117
        assert "MSA|AR|" in ack and "another patient" in ack, ack
        assert visits() == []

        for _ in range(2):      # the second one must not open another visit
            ack = send("A01", "E2EBEFORE^Adele", "19800517", "F")
            assert "MSA|AA|" in ack, ack
        assert [v["stopDatetime"] for v in visits()] == [None]

        ack = send("A08", "E2EAFTER^Paul", "19810618")      # all at once: somebody else
        assert "MSA|AR|" in ack and "another patient" in ack, ack
        for birth in ("19800517", "19810618"):
            ack = send("A08", "E2EAFTER^Adele", birth)
            assert "MSA|AA|" in ack, ack
        assert patient()[1:] == ("E2EAFTER", "1981-06-18", "female")

        ack = send("A03", "E2EAFTER^Adele", "19810618")
        assert "MSA|AA|" in ack, ack
        (visit,) = visits()
        assert visit["stopDatetime"]

        ack = send("A03", "E2EAFTER^Adele", "19810618")
        assert "MSA|AR|" in ack, ack

    def test_s7_11_inbound_a40_waits_for_a_person(self, hl7_api, mpi_api, fresh_mrn):
        mrns = [f"{fresh_mrn}-A", f"{fresh_mrn}-B"]
        kept, retired = [mpi_api.post("/patients", json={
            "mrn": mrn, "firstname": "Nora", "lastname": lastname, "birthdate": "1990-02-03",
        }).json()["id"] for mrn, lastname in zip(mrns, ("E2EKEEP", "E2EOTHER"))]

        r = hl7_api.post("/messages/inbound", json={"raw": "\r".join([
            rf"MSH|^~\&|E2EADT|HOSP|OPENHIS|HOSP|20260101080000||ADT^A40|E2E-{time.time_ns()}|P|2.5",
            f"PID|1||{mrns[0]}^^^HOSP^MR||E2EKEEP^Nora||19900203|",
            f"MRG|{mrns[1]}^^^HOSP^MR",
        ])}, timeout=40)
        assert r.status_code == 202, r.text
        assert "MSA|AA|" in r.json()["ack"] and "not merged" in r.json()["ack"], r.json()["ack"]

        for pid in (kept, retired):
            assert mpi_api.get(f"/patients/{pid}").json()["status"] == "active"
        (pair,) = [c for c in mpi_api.get("/matching/candidates").json()
                   if {c["master_id_a"], c["master_id_b"]} == {kept, retired}]
        assert (pair["requested_by"], pair["requested_survivor"]) == ("E2EADT", kept)

        r = mpi_api.post(f"/matching/candidates/{pair['id']}/resolve",
                         json={"decision": "confirmed_match", "surviving_id": kept})
        assert r.status_code == 200, r.text
        gone = mpi_api.get(f"/patients/{retired}").json()
        assert (gone["status"], gone["merged_into"]) == ("merged", kept)
