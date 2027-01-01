"""DEF-059: a laboratory result reaches the software of the site, once and in order.

The receiver is a real MLLP server on this computer; the integration-hub is faked
at the HTTP boundary.
"""
import asyncio

import httpx
import pytest
import respx

HUB = "http://hub-hl7-test:8012/api/context/lab-results"


def result(value="7.9", version="obs-1/1", report="LAB-1", **fields):
    """The answer of the hub: services/integration-hub/app/lab_results.py."""
    return {
        "report_id": report, "version": version,
        "patient": {"mrn": "H-7/26", "firstname": "Zoé", "lastname": "N'Doye",
                    "birthdate": "1985-05-05", "sex": "female"},
        "specimen": {"number": "DEV01260000000000016-1", "type": "Whole Blood"},
        "results": [{"code": "718-7", "name": "HGB(Whole Blood)", "value": value, "unit": "g/dl",
                     "date": "2026-12-27"}], **fields}


class Site:
    """The hub and the receiver around the gateway."""

    def __init__(self, router, results_out):
        self.out = results_out
        self.results = {"LAB-1": result()}
        self.status: dict[str, tuple[int, str]] = {}      # refusals of the hub, by report
        self.received: list[dict] = []
        self.answer = "AA"                                # None: closes without an answer
        self.listening = True
        router.post(url__regex=r".*/protocol/openid-connect/token").mock(
            return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 300}))
        router.get(url__startswith=HUB).mock(side_effect=self._hub)

    def _hub(self, request):
        assert request.headers["Authorization"] == "Bearer t"
        report = request.url.path.split("/")[-1]
        if report in self.status:
            code, detail = self.status[report]
            return httpx.Response(code, json={"detail": detail})
        return httpx.Response(200, json=self.results[report])

    async def _receive(self, raw, unreadable=None):
        from builder import build_ack
        from parser import parse
        message = parse(raw)
        self.received.append(message)
        if self.answer is None:
            raise ConnectionResetError
        return build_ack(message["control_id"], self.answer, "Unknown test")

    def event(self, report="LAB-1"):
        from bus_consumer import _HANDLERS
        asyncio.run(_HANDLERS["lab_result.ready"]({"oe_id": report, "subject": "Patient/oe-9"}))

    def send(self):
        """One round of the loop."""
        async def scenario():
            from mllp import start_server

            async def silent(reader, writer):
                await reader.readuntil(b"\x1c")
                self.received.append("no answer")
                writer.close()
            if self.answer is None:
                server = await asyncio.start_server(silent, "127.0.0.1", 0)
            else:
                server = await start_server("127.0.0.1", 0, self._receive)
            self.out.ORU_MLLP_PORT = server.sockets[0].getsockname()[1]
            if not self.listening:
                server.close()
            await self.out.send_pending()
            server.close()
        asyncio.run(scenario())

    def rows(self):
        from database import get_db
        with get_db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM messages ORDER BY id")]

    def statuses(self):
        return [r["status"] for r in self.rows()]

    def values(self):
        """What the receiver got: (value, result status)."""
        return [(o["value"], o["status"]) for m in self.received
                for order in m["orders"] for o in order["observations"]]


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("ORU_MLLP_HOST", "127.0.0.1")
    monkeypatch.setenv("INTEGRATION_HUB_URL", "http://hub-hl7-test:8012")
    import results_out
    with respx.mock(assert_all_called=False) as router:
        yield Site(router, results_out)


def test_a_result_arrives_with_all_that_identifies_it(site):
    site.event()
    site.send()
    [message] = site.received
    assert message["msg_type"] == "ORU^R01" and message["charset"] == "UNICODE UTF-8"
    assert (message["mrn"], message["patient_name"], message["birthdate"], message["sex"]) == (
        "H-7/26", "Zoé N'Doye", "19850505", "F")
    [order] = message["orders"]
    assert (order["filler_order_id"], order["observed_at"], order["status"]) == (
        "LAB-1", "20261227", "F")
    [value] = order["observations"]
    assert (value["code"], value["name"], value["system"]) == ("718-7", "HGB(Whole Blood)", "LN")
    assert (value["value_type"], value["value"], value["unit"], value["status"]) == (
        "NM", "7.9", "g/dl", "F")
    # OpenELIS does not say that it is normal.
    assert value["abnormal_flag"] == value["reference_range"] == ""

    [row] = site.rows()
    assert (row["direction"], row["status"], row["ack_status"]) == ("outbound", "sent", "AA")
    assert (row["patient_id"], row["patient_name"]) == ("H-7/26", "Zoé N'Doye")
    assert "SPM|1|^DEV01260000000000016-1||^Whole Blood" in row["raw"]
    site.send()
    assert len(site.received) == 1


@pytest.mark.parametrize("code,name,value,kind", [
    (None, "Malaria smear", "Positive", "ST"),
    ("718-7", "HGB", "<0.5", "ST"),
    ("718-7", "HGB", "-1.5", "NM"),
    ("718-7", "HGB", "7,9", "ST"),
    ("718-7", "HGB", "10^3 | R&D ~ \\ end", "ST"),
])
def test_a_value_keeps_its_text(site, code, name, value, kind):
    site.results["LAB-1"]["results"] = [
        {"code": code, "name": name, "value": value, "unit": "", "date": "2026-12-27"}]
    site.event()
    site.send()
    [observation] = site.received[0]["orders"][0]["observations"]
    assert (observation["value"], observation["value_type"]) == (value, kind)
    assert (observation["code"], observation["system"]) == ((code, "LN") if code else (name, "L"))


def test_several_answers_to_one_test_stay_apart(site):
    site.results["LAB-1"]["results"] = [
        {"code": "600-7", "name": "Culture", "value": v, "unit": "", "date": "2026-12-27"}
        for v in ("E. coli", "S. aureus\nfew colonies")]
    site.event()
    site.send()
    observations = site.received[0]["orders"][0]["observations"]
    assert [o["sub_id"] for o in observations] == ["1", "2"]
    assert observations[1]["value"] == "S. aureus\\.br\\few colonies", "one line, one segment"


def test_without_a_receiver_nothing_is_kept(site):
    site.out.ORU_MLLP_HOST = ""
    site.event()
    assert site.rows() == []


def test_a_correction_says_that_it_is_one(site):
    site.event()
    site.send()
    site.results["LAB-1"] = result("8.4", "obs-1/2")
    site.event()
    site.send()
    assert site.values() == [("7.9", "F"), ("8.4", "C")]
    assert {m["orders"][0]["filler_order_id"] for m in site.received} == {"LAB-1"}


def test_the_same_event_twice_is_sent_once(site):
    site.event()
    site.event()
    site.send()
    site.event()
    site.send()
    assert len(site.received) == 1
    assert site.statuses() == ["sent"]


@pytest.mark.parametrize("fault", ["listening", "answer"])
def test_results_wait_for_the_receiver_in_order(site, fault):
    setattr(site, fault, None)
    site.event()
    site.send()
    assert site.statuses() == ["pending"] and "Not sent yet" in site.rows()[0]["error_msg"]
    site.results["LAB-1"] = result("8.4", "obs-1/2")
    site.results["LAB-2"] = result("85", "obs-2/1", "LAB-2")
    site.event()
    site.event("LAB-2")
    site.send()
    first = site.rows()[0]["control_id"]

    site.listening, site.answer, site.received = True, "AA", []
    site.send()
    assert site.values() == [("7.9", "F"), ("8.4", "C"), ("85", "F")]
    assert site.received[0]["control_id"] == first, "the receiver may have had it already"
    assert site.statuses() == ["sent"] * 3
    assert [r["error_msg"] for r in site.rows()] == [None] * 3


def test_a_silent_receiver_does_not_fill_the_log(site, caplog):
    """Off for eight hours, it had 1,680 lines: soon nothing else would be left in the log."""
    def said():
        return [r.levelname for r in caplog.records if r.name == "hl7.results_out"]
    caplog.set_level("INFO")
    site.listening = False
    site.event()
    for _ in range(3):
        site.send()
    assert said() == ["WARNING"]
    site.out.SAY_AGAIN_S = 0            # an hour later
    site.send()
    assert said() == ["WARNING"] * 2
    site.listening = True
    site.send()
    site.send()
    assert said() == ["WARNING"] * 2 + ["INFO"] and site.statuses() == ["sent"]


def test_a_refusal_is_shown_and_does_not_hold_the_others_back(site):
    site.answer = "AE"
    site.event()
    site.send()
    [row] = site.rows()
    assert (row["status"], row["ack_status"]) == ("error", "AE")
    assert "Unknown test" in row["error_msg"]
    site.answer = "AA"
    site.results["LAB-2"] = result("85", "obs-2/1", "LAB-2")
    site.event("LAB-2")
    site.send()
    assert site.statuses() == ["error", "sent"]


def resend(site, mid=1):
    from fastapi.testclient import TestClient
    import main
    return TestClient(main.app).post(f"/api/messages/{mid}/resend").status_code


def test_a_refused_result_can_be_sent_again(site):
    site.answer = "AR"
    site.event()
    site.send()
    site.answer, site.received = "AA", []
    assert resend(site) == 200
    site.send()
    assert site.values() == [("7.9", "F")] and site.statuses() == ["sent"]
    assert resend(site) == 409, "nothing to send again"


def test_sending_again_never_brings_back_an_old_value(site):
    site.answer = "AR"
    site.event()
    site.send()
    site.answer, site.received = "AA", []
    site.results["LAB-1"] = result("8.4", "obs-1/2")
    site.event()
    site.send()
    assert resend(site) == 200
    site.send()
    assert site.values() == [("8.4", "F")]
    assert site.statuses() == ["sent"]


@pytest.mark.parametrize("code", [404, 422])
def test_what_the_hub_cannot_give_is_shown_with_its_reason(site, code):
    site.status["LAB-1"] = (code, "the patient has no number")
    site.event()
    site.send()
    assert site.received == [] and site.statuses() == ["error"]
    assert site.rows()[0]["error_msg"] == "the patient has no number"
    del site.status["LAB-1"]            # the laboratory gives a number to the patient
    assert resend(site) == 200
    site.send()
    assert site.values() == [("7.9", "F")]


def test_a_result_being_corrected_waits_for_its_validation(site):
    site.status["LAB-1"] = (409, "the laboratory is correcting this result")
    site.event()
    site.send()
    assert site.received == site.rows() == []
    del site.status["LAB-1"]
    site.results["LAB-1"] = result("8.4", "obs-1/2")
    site.event()
    site.send()
    assert site.values() == [("8.4", "F")]


def test_an_outage_of_the_hub_loses_nothing(site):
    site.status["LAB-1"] = (503, "HTTP 503 from GET openmrs")
    site.results["LAB-2"] = result("85", "obs-2/1", "LAB-2")
    site.event()
    site.event("LAB-2")
    site.send()
    assert site.values() == [("85", "F")], "one result that cannot be read holds back no other"
    assert site.statuses() == ["pending", "sent"]
    del site.status["LAB-1"]
    site.send()
    assert site.statuses() == ["sent", "sent"]


def test_the_loop_runs_only_with_a_receiver(site, monkeypatch):
    import main
    started = []

    async def forever(name):
        started.append(name)
        await asyncio.Event().wait()
    monkeypatch.setattr(main.bus_consumer, "consume_loop", lambda: forever("bus"))
    monkeypatch.setattr(main.results_out, "send_loop", lambda: forever("results"))

    async def run():
        async with main.lifespan(main.app):
            await asyncio.sleep(0)
    asyncio.run(run())
    monkeypatch.setattr(main.results_out, "ORU_MLLP_HOST", "")
    asyncio.run(run())
    assert sorted(started) == ["bus", "bus", "results"]
