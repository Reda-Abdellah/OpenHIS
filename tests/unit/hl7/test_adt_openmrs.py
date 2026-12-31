"""
ADT messages must do in OpenMRS what their acknowledgement says (DEF-050).
"""
import asyncio

import httpx
import pytest


def adt(event: str, pid: str = "PID|1||MRN1^^^H||DOE^Jane||19800517|F", ctrl: str = "") -> str:
    return (f"MSH|^~\\&|ADT|H|OPENHIS|H|20260101080000||ADT^{event}|{ctrl or event}|P|2.5\r"
            f"EVN|{event}|20260101080000\r{pid}\rPV1|1|I|WARD^101^A\r")


def send(*messages: str) -> list[str]:
    """Handle messages one after the other → MSA segments of the answers."""
    async def scenario():
        from handlers import dispatch
        return [await dispatch(m) for m in messages]
    return [next(s for s in ack.split("\r") if s.startswith("MSA"))
            for ack in asyncio.run(scenario())]


def last_row() -> dict:
    from database import get_db
    with get_db() as db:
        return dict(db.execute("SELECT * FROM messages ORDER BY id DESC").fetchone())


class TestAdmission:
    @pytest.mark.parametrize("event", ["A01", "A04"])
    def test_unknown_patient_is_registered(self, omrs, event):
        assert send(adt(event))[0].startswith(f"MSA|AA|{event}|")
        (patient,) = omrs.patients.values()
        assert patient["identifier"] == [
            {"use": "official", "type": {"text": "OpenMRS ID"}, "value": "100000Y"},
            {"use": "usual", "type": {"text": "Legacy ID"}, "value": "MRN1"}]
        assert (patient["name"][0]["family"], patient["name"][0]["given"]) == ("DOE", ["Jane"])
        assert (patient["gender"], patient["birthDate"]) == ("female", "1980-05-17")
        assert len(omrs.visits) == (1 if event == "A01" else 0)

    def test_register_then_admit_and_send_both_again(self, omrs):
        messages = [adt("A04"), adt("A01")]
        assert all(a.startswith("MSA|AA|") for a in send(*messages, *messages))
        assert omrs.writes == ["create", "open"]

    def test_second_admission_opens_no_second_visit(self, omrs):
        omrs.add_patient("MRN1")
        first, second = send(adt("A01"), adt("A01", ctrl="OTHER"))
        assert (first, second[:13]) == ("MSA|AA|A01|ADT^A01 accepted", "MSA|AA|OTHER|")
        assert "already open" in second
        assert len(omrs.visits) == 1

    def test_answer_lost_after_the_visit_was_opened(self, omrs):
        def opened_then_lost(request):
            omrs._open(request)
            raise httpx.ReadTimeout("lost")
        omrs.encounter.mock(side_effect=opened_then_lost)
        assert "|AE|" in send(adt("A01"))[0]
        assert "|AA|" in send(adt("A01"))[0]
        assert len(omrs.visits) == 1

    def test_first_name_is_needed_to_register(self, omrs):
        """OpenMRS refuses a patient without one: sending it again is useless."""
        for pid in ("PID|1||MRN1||DOE||19800517|F", 'PID|1||MRN1||DOE^""||19800517|F'):
            ack = send(adt("A04", pid, ctrl=str(len(pid))))[0]
            assert "|AR|" in ack and "PID-5" in ack
        assert omrs.patients == {}

    def test_delete_marker_is_not_an_identifier(self, omrs):
        assert "|AR|" in send(adt("A04", 'PID|1||""||DOE^Jane||19800517|F'))[0]
        assert omrs.patients == {}


class TestDischarge:
    def test_open_visit_is_closed(self, omrs):
        assert send(adt("A01"), adt("A03"))[1] == "MSA|AA|A03|ADT^A03 accepted"
        (visit,) = omrs.visits.values()
        assert visit["stopDatetime"] >= visit["startDatetime"]
        # The next stay is a new visit.
        send(adt("A01", ctrl="NEXT"))
        assert len(omrs.visits) == 2 and len(omrs.open_visits()) == 1

    @pytest.mark.parametrize("known", [True, False])
    def test_nothing_to_close_is_refused(self, omrs, known):
        if known:
            omrs.add_patient("MRN1")
        ack = send(adt("A03"))[0]
        assert ack.startswith("MSA|AR|A03|") and "No open visit" in ack
        assert last_row()["status"] == "error"
        assert omrs.writes == []

    def test_several_open_visits_are_left_alone(self, omrs):
        patient = omrs.add_patient("MRN1")
        for uuid in ("v1", "v2"):
            omrs.visits[uuid] = {"uuid": uuid, "patient": patient["id"], "stopDatetime": None}
        assert "|AR|" in send(adt("A03"))[0]
        assert len(omrs.open_visits()) == 2

    def test_answer_lost_after_the_visit_was_closed(self, omrs):
        def closed_then_lost(request, uuid):
            omrs._close(request, uuid)
            raise httpx.ReadTimeout("lost")
        send(adt("A01"))
        omrs.close.mock(side_effect=closed_then_lost)
        assert "|AE|" in send(adt("A03"))[0]
        assert "|AA|" in send(adt("A03"))[0]
        assert omrs.writes.count("close") == 1

    def test_retry_never_closes_the_next_stay(self, omrs):
        send(adt("A01"))
        omrs.close.mock(return_value=httpx.Response(500))
        assert "|AE|" in send(adt("A03"))[0]
        omrs.close.mock(side_effect=omrs._close)
        first = omrs.open_visits()[0]
        first["stopDatetime"] = "closed in OpenMRS meanwhile"
        send(adt("A01", ctrl="NEXT"))
        assert "|AA|" in send(adt("A03"))[0]
        assert len(omrs.open_visits()) == 1


class TestUpdate:
    def update(self, omrs, name="", birth="", sex="") -> tuple[str, dict]:
        patient = omrs.add_patient("MRN1")
        return send(adt("A08", f"PID|1||MRN1||{name}||{birth}|{sex}"))[0], patient

    def test_name_and_sex(self, omrs):
        ack, patient = self.update(omrs, "MARTIN^Paule", "19800517", "M")
        assert ack == "MSA|AA|A08|ADT^A08 accepted"
        # The middle name and the other name are not in the message: kept.
        assert patient["name"] == [
            {"id": "name-1", "family": "MARTIN", "given": ["Paule", "Ellen"]},
            {"id": "alias-1", "family": "ROE", "given": ["Jane"]}]
        assert (patient["birthDate"], patient["gender"]) == ("1980-05-17", "male")

    @pytest.mark.parametrize("fields,expected", [
        ({"name": "MARTIN"}, ("MARTIN", "Jane", "1980-05-17", "female")),
        ({"name": "^Paule"}, ("DOE", "Paule", "1980-05-17", "female")),
        ({"birth": "19810618"}, ("DOE", "Jane", "1981-06-18", "female")),
        ({"birth": "1981"}, ("DOE", "Jane", "1981", "female")),
        ({"birth": "1980"}, ("DOE", "Jane", "1980-05-17", "female")),   # less precise
        ({"sex": "U"}, ("DOE", "Jane", "1980-05-17", "unknown")),
    ])
    def test_only_what_the_message_holds(self, omrs, fields, expected):
        ack, patient = self.update(omrs, **fields)
        assert "|AA|" in ack
        name = patient["name"][0]
        assert (name["family"], name["given"][0], patient["birthDate"],
                patient["gender"]) == expected

    @pytest.mark.parametrize("fields", [
        {"name": "DOE^John", "birth": "19850101", "sex": "M"}, {"name": "MARTIN^Jane", "birth": "19810618"},
        {"name": "DURAND^Paul"}])
    def test_one_that_makes_someone_else_of_the_patient_is_refused(self, omrs, fields):
        """DEF-117: a relative, or a message with the wrong number."""
        ack, _ = self.update(omrs, **fields)
        assert "|AR|" in ack and "another patient" in ack
        assert omrs.writes == []

    @pytest.mark.parametrize("name", ["UNKNOWN", "INCONNU"])
    def test_who_was_unknown_is_identified(self, omrs, name):
        omrs.add_patient("MRN1")["name"][0] |= {"family": name, "given": [name]}
        assert "|AA|" in send(adt("A08", "PID|1||MRN1||DIALLO^Awa||19620411|F"))[0]

    def test_empty_fields_change_nothing(self, omrs):
        ack, _ = self.update(omrs)
        assert ack == "MSA|AA|A08|ADT^A08 accepted"
        assert omrs.writes == []

    @pytest.mark.parametrize("fields", [
        {"name": '""'}, {"name": '""^""'}, {"birth": '""'}, {"sex": '""'}, {"sex": "X"}])
    def test_what_is_not_applied_is_said(self, omrs, fields):
        ack, _ = self.update(omrs, **fields)
        assert "|AA|" in ack and "not applied" in ack
        assert omrs.writes == []

    def test_unknown_patient_is_registered(self, omrs):
        assert "|AA|" in send(adt("A08"))[0]
        assert omrs.writes == ["create"]

    def test_comma_in_an_identifier_is_not_a_list(self, omrs):
        """In a FHIR search "A,B" means A or B: the wrong patient would be renamed."""
        other = omrs.add_patient("A")
        right = omrs.add_patient("A,B")
        send(adt("A08", "PID|1||A,B||MARTIN"))
        assert (other["name"][0]["family"], right["name"][0]["family"]) == ("DOE", "MARTIN")

    def test_identifier_shared_by_two_patients(self, omrs):
        omrs.add_patient("MRN1")
        omrs.add_patient("mrn1")
        assert "|AE|" in send(adt("A08", "PID|1||MRN1||MARTIN"))[0]
        assert omrs.writes == []


def test_transfer_says_that_the_ward_is_not_recorded(omrs):
    omrs.add_patient("MRN1")
    ack = send(adt("A02"))[0]
    assert ack.startswith("MSA|AA|A02|") and "not recorded" in ack
    assert omrs.writes == []


class TestWhoIsIt:
    """DEF-117: only the first number of PID-3 was read, and nothing else compared."""

    @pytest.mark.parametrize("numbers,mrn", [
        ("1001^^^SITE^VN~MRN1^^^SITE^MR", "MRN1"),
        ("123456^^^STATE^SS~MRN1^^^SITE^mr~MRN1^^^OTHER^MR", "MRN1"),
        ("MRN1^^^SITE^PI~1001^^^STATE&1.2.250.1.213.1.4.8&ISO^INS", "MRN1"),
        ("1001^^^SITE^PI~MRN1^^^SITE^MR", "MRN1"),
        ("MRN1^^^SITE^XX", "MRN1"),
        ('""~MRN1', "MRN1"),
        ("1001^^^SITE^VN~MRN1", "MRN1"),
        ("1001~MRN1", None),
        ("1001^^^STATE^SS~MRN1", None),
        ("1001^^^SITE^AN", None),
        ("^^^SITE^MR~1001^^^SITE^VN", None),
        ("MRN1^^^SITE^MR~1001^^^OTHER^MR", None),
    ])
    def test_which_number_is_the_hospital_number(self, omrs, numbers, mrn):
        visitor, patient = omrs.add_patient("1001"), omrs.add_patient("MRN1")
        ack = send(adt("A08", f"PID|1||{numbers}||MARTIN^Jane||19800517|F"))[0]
        assert ack.split("|")[1] == ("AA" if mrn else "AR"), ack
        assert (visitor["name"][0]["family"], patient["name"][0]["family"]) == (
            "DOE", "MARTIN" if mrn else "DOE")

    @pytest.mark.parametrize("event", ["A01", "A02", "A03", "A04", "A08"])
    @pytest.mark.parametrize("who", ["DURAND^Paul||19500101|M", "DURAND^Paul|||M", "DOE^John||19850101|M"])
    def test_the_number_of_someone_else_is_refused(self, omrs, event, who):
        """Jane Doe, born in 1980, has it."""
        omrs.add_patient("MRN1")
        ack = send(adt(event, f"PID|1||MRN1||{who}"))[0]
        assert "|AR|" in ack and "another patient" in ack
        assert omrs.writes == []

    def test_an_error_in_the_birth_date_does_not_stop_an_admission(self, omrs):
        omrs.add_patient("MRN1")
        assert "|AA|" in send(adt("A01", "PID|1||MRN1||DOE^Jane||19801705|F"))[0]
        assert len(omrs.open_visits()) == 1
