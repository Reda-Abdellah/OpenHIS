"""
Inbound messages: what the sender is told must match what happened (DEF-018).

AA = stored and handled, AE = stored but handling failed, AR = stored but
refused. Messages go through the real MLLP server or the HTTP route; only
OpenMRS (respx) and Redis (fakeredis) are replaced.
"""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

VT, FS, CR = b"\x0b", b"\x1c", b"\x0d"

MSH = "MSH|^~\\&|LAB|H|OPENHIS|H|20260101080000||{type}|{ctrl}|P|2.5\r"
PID = "PID|1||MRN1^^^H||DOE^Jane||19800101|F\r"
ORU = (
    MSH.format(type="ORU^R01^ORU_R01", ctrl="C1") + PID
    + "OBR|1|O1|F1|LYTES^Electrolytes|||20260101073000||||||||||||||||||F\r"
    + "OBX|1|NM|K^Potassium^L||7.9|mmol/L|3.5-5.1|HH|||F\r"
    + "OBX|2|NM|WBC^Leucocytes^L||7.1|10\\S\\3/uL|4-11|N|||P\r"
    + "OBR|2|O2|F2|NOTE^Comment\r"
    + "OBX|1|TX|TXT^Text^L||R\\T\\D ok\r"
)
ADT_A04 = MSH.format(type="ADT^A04", ctrl="C2") + PID
ADT_A01 = MSH.format(type="ADT^A01^ADT_A01", ctrl="C3") + PID


def send(*messages: str) -> list[tuple[str, str]]:
    """Send messages one after the other over MLLP → [(ack code, control id)]."""
    async def scenario():
        from handlers import dispatch
        from mllp import start_server
        server = await start_server("127.0.0.1", 0, dispatch)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        acks = []
        for message in messages:
            writer.write(VT + message.encode() + FS + CR)
            ack = await asyncio.wait_for(reader.readuntil(FS + CR), 5)
            msa = next(s for s in ack.decode().split("\r") if s.startswith("MSA"))
            acks.append(tuple(msa.split("|")[1:3]))
        writer.close()
        server.close()
        return acks
    return asyncio.run(scenario())


def rows() -> list[dict]:
    from database import get_db
    with get_db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM messages ORDER BY id")]


class TestResults:
    def test_oru_is_stored_and_published_with_every_observation(self, bus, openmrs):
        assert send(ORU) == [("AA", "C1")]

        (row,) = rows()
        assert (row["direction"], row["msg_type"], row["status"]) == (
            "inbound", "ORU^R01", "processed")
        assert row["raw"] == ORU

        ((event, payload),) = bus()
        assert event == "observation.received"
        assert payload["message_id"] == row["id"]
        assert payload["mrn"] == "MRN1"
        assert payload["birthdate"] == "1980-01-01"
        first, second = payload["orders"]
        assert (first["order_id"], first["code"], first["status"]) == ("O1", "LYTES", "F")
        assert first["observations"][0] == {
            "code": "K", "name": "Potassium", "system": "L", "sub_id": "",
            "value_type": "NM", "value": "7.9", "unit": "mmol/L",
            "reference_range": "3.5-5.1", "abnormal_flag": "HH", "status": "F",
            "observed_at": "",
        }
        assert first["observations"][1]["unit"] == "10^3/uL"
        assert first["observations"][1]["status"] == "P"
        assert second["order_id"] == "O2"
        assert [o["value"] for o in second["observations"]] == ["R&D ok"]

    def test_result_text_with_a_line_break_is_not_cut(self, bus):
        send(MSH.format(type="ORU^R01", ctrl="C1") + PID
             + "OBR|1|O1\rOBX|1|TX|T||line one\nline two||||||F\r")
        ((_, payload),) = bus()
        (obx,) = payload["orders"][0]["observations"]
        assert (obx["value"], obx["status"]) == ("line one\nline two", "F")

    def test_result_that_cannot_be_published_is_not_accepted(self, bus):
        bus.server.connected = False
        assert send(ORU) == [("AE", "C1")]
        (row,) = rows()
        assert row["status"] == "error"
        assert row["error_msg"]

        # The sender keeps the message and sends it again later.
        bus.server.connected = True
        assert send(ORU) == [("AA", "C1")]
        (row,) = rows()
        assert (row["status"], row["error_msg"]) == ("processed", None)
        assert len(bus()) == 1

    def test_result_is_not_accepted_without_a_bus(self, monkeypatch):
        import handlers
        monkeypatch.setattr(handlers, "REDIS_URL", "")
        assert send(ORU) == [("AE", "C1")]


class TestAdmissions:
    def test_new_patient_is_created(self, openmrs):
        assert send(ADT_A04) == [("AA", "C2")]
        patient = json.loads(openmrs.create.calls.last.request.content)
        assert patient["birthDate"] == "1980-01-01"
        assert rows()[0]["status"] == "processed"

    def test_three_part_message_type_is_handled(self, openmrs):
        """ADT^A01^ADT_A01 is the normal v2.5 spelling of ADT^A01."""
        assert send(ADT_A01) == [("AA", "C3")]
        assert openmrs.encounter.call_count == 1

    @pytest.mark.parametrize("answer", [
        httpx.Response(302, headers={"location": "/login"}),
        httpx.Response(500),
        httpx.Response(200, html="<title>Login</title>"),
        httpx.ConnectError("refused"),
    ])
    def test_openmrs_failure_is_reported(self, openmrs, answer):
        openmrs.search.mock(side_effect=[answer])
        assert send(ADT_A04) == [("AE", "C2")]
        # A failed search is not "patient unknown": creating one would duplicate.
        assert openmrs.create.call_count == 0
        (row,) = rows()
        assert row["status"] == "error"
        assert "OpenMRS" in row["error_msg"]

    def test_partial_failure_is_reported(self, openmrs):
        openmrs.encounter.mock(return_value=httpx.Response(400))
        assert send(ADT_A01) == [("AE", "C3")]
        assert rows()[0]["status"] == "error"


class TestRefusedMessages:
    @pytest.mark.parametrize("message", [
        MSH.format(type="ADT^A11", ctrl="C9") + PID,                       # not supported
        MSH.format(type="ADT^A04", ctrl="C9") + "PID|1||||DOE^Jane\r",     # no identifier
        MSH.format(type="ORU^R01", ctrl="C9") + PID + "OBR|1|O1\r"
        + PID.replace("MRN1", "MRN2") + "OBR|1|O2\r",                      # two patients
    ], ids=["type", "no-mrn", "two-patients"])
    def test_refused_and_stored(self, bus, openmrs, message):
        assert send(message) == [("AR", "C9")]
        (row,) = rows()
        assert row["status"] == "error"
        assert row["error_msg"]
        assert bus() == []
        assert openmrs.create.call_count == 0

    def test_not_hl7_is_stored(self):
        assert send("NOT HL7")[0][0] == "AE"
        (row,) = rows()
        assert (row["raw"], row["status"]) == ("NOT HL7", "error")

    def test_message_that_cannot_be_stored_is_not_accepted(self, bus, monkeypatch):
        import database
        monkeypatch.setattr(database, "DBPATH", "/proc/none/hl7.db")
        assert send(ORU) == [("AE", "C1")]
        assert bus() == []

    def test_reason_stays_on_the_msa_line(self):
        from builder import build_ack
        ack = build_ack("C1", "AE", "bad\nthing | here\rMSA|AA|C1")
        assert ack.count("\r") == 2 and "\n" not in ack
        assert ack.split("\r")[1].count("|") == 3


class TestRetransmission:
    def test_same_message_is_handled_once(self, bus):
        assert send(ORU, ORU) == [("AA", "C1")] * 2
        # Some senders stamp MSH-7 again when they resend.
        assert send(ORU.replace("20260101080000", "20260101080500")) == [("AA", "C1")]
        assert len(rows()) == 1
        assert len(bus()) == 1

    def test_same_control_id_with_other_content_is_another_message(self, bus):
        assert send(ORU, ORU.replace("|7.9|", "|4.1|")) == [("AA", "C1")] * 2
        assert len(rows()) == 2
        assert [p["orders"][0]["observations"][0]["value"] for _, p in bus()] == ["7.9", "4.1"]

    def test_copies_arriving_together_are_handled_once(self, bus):
        async def scenario():
            from handlers import dispatch
            return await asyncio.gather(*(dispatch(ORU) for _ in range(5)))
        assert all("MSA|AA|C1" in ack for ack in asyncio.run(scenario()))
        assert len(rows()) == 1
        assert len(bus()) == 1


class TestHttpRoute:
    def test_ack_is_given_after_handling(self, client, bus):
        r = client.post("/api/messages/inbound", json={"raw": ORU})
        assert r.status_code == 202
        assert r.json()["status"] == "accepted"
        assert "MSA|AA|C1" in r.json()["ack"]
        assert len(bus()) == 1

    def test_failure_is_reported(self, client, openmrs):
        openmrs.search.mock(return_value=httpx.Response(500))
        body = client.post("/api/messages/inbound", json={"raw": ADT_A04}).json()
        assert body["status"] == "error"
        assert "MSA|AE|C2" in body["ack"]
        assert client.get(f"/api/messages/{body['msg_id']}").json()["status"] == "error"


class TestEventContract:
    """Exact fields of the event: changing them breaks its consumers."""

    def test_observation_received_fields(self, bus):
        send(ORU)
        ((_, payload),) = bus()
        assert set(payload) == {
            "source", "message_id", "control_id", "sending_app",
            "mrn", "lastname", "firstname", "birthdate", "sex", "orders", "left_out"}
        assert set(payload["orders"][0]) == {
            "order_id", "filler_order_id", "code", "name", "system",
            "observed_at", "status", "observations"}

    def test_manifest_declares_published_events(self):
        import handlers
        manifest = json.loads(
            (Path(handlers.__file__).parent / "openhis.service.json").read_text())
        assert manifest["bus"]["publishes"] == ["observation.received"]


def test_what_openmrs_does_not_show_is_said_to_the_sender(bus):
    """DEF-119: "RESULT INVALID", in a comment, was left out without a word."""
    from handlers import dispatch
    ack = asyncio.run(dispatch(ORU + "NTE|1|L|GROSSLY HEMOLYZED - RESULT INVALID\r"
                               + "OBR|3|O3|F3|CBC^Blood count^L||||||||||||||||||||||X\r"))
    left_out = "1 comment(s) (NTE), 1 test(s) without a result (OBR)"
    assert f"MSA|AA|C1|Not in OpenMRS: {left_out}" in ack
    [(_, event)], [message] = bus(), rows()
    assert event["left_out"] == left_out
    assert (message["status"], message["error_msg"]) == ("processed", f"Not in OpenMRS: {left_out}")
