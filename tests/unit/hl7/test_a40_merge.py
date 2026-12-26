"""
ADT^A40 patient merge (DEF-021).

The message never merges anybody: joining the records of two people by mistake
cannot be undone. The MPI queues the pair, and a person decides there.
"""
import asyncio
import json

import httpx
import pytest

REQUESTS = "http://mpi:8007/api/matching/requests"
A40 = (
    "MSH|^~\\&|EHR|H|OPENHIS|H|20260101080000||ADT^A40^ADT_A39|M1|P|2.5\r"
    "PID|1||NEW1^^^H||DOE^Jane||19800101|F\r"
    "MRG|OLD1^^^H\r"
)


@pytest.fixture
def mpi(openmrs):
    """The one MPI route in use. Any other request, to OpenMRS too, fails the test."""
    return openmrs.post(REQUESTS).mock(
        return_value=httpx.Response(201, json={"status": "pending", "id": 7}))


def send(message: str = A40) -> str:
    from handlers import dispatch
    ack = asyncio.run(dispatch(message))
    return next(s for s in ack.split("\r") if s.startswith("MSA"))


def row() -> dict:
    from database import get_db
    with get_db() as db:
        (only,) = db.execute("SELECT * FROM messages").fetchall()
    return dict(only)


def test_merge_is_left_to_a_person(mpi, bus):
    msa = send()
    assert msa.startswith("MSA|AA|M1|")
    assert "not merged" in msa and "review" in msa
    ((call),) = mpi.calls
    assert call.request.headers["authorization"] == "Bearer t"
    assert json.loads(call.request.content) == {
        "surviving_mrn": "NEW1",   # PID-3
        "retired_mrn": "OLD1",     # MRG-1
        "requested_by": "EHR"}     # MSH-3
    assert row()["status"] == "processed"
    assert "not merged" in row()["error_msg"]
    assert bus() == []             # patient.merged comes from the MPI, once merged


def test_patients_already_merged(mpi, bus):
    mpi.mock(return_value=httpx.Response(200, json={"status": "already_merged"}))
    msa = send()
    assert msa.startswith("MSA|AA|M1|")
    assert "already" in msa


def test_unknown_patient_is_reported(mpi):
    mpi.mock(return_value=httpx.Response(404, json={"detail": "Unknown patient"}))
    assert send().startswith("MSA|AE|M1|")
    assert row()["status"] == "error"
    assert "PID-3" in row()["error_msg"] and "MRG-1" in row()["error_msg"]


@pytest.mark.parametrize("failure", [
    dict(side_effect=httpx.ConnectError("refused")),
    dict(return_value=httpx.Response(403)),
    dict(return_value=httpx.Response(500)),
])
def test_request_that_is_not_recorded_is_never_accepted(mpi, failure):
    mpi.mock(**failure)
    assert send().startswith("MSA|AE|M1|MPI ")
    assert row()["status"] == "error"


@pytest.mark.parametrize("mrg", ["", "MRG|OLD1^^^H\rMRG|OLD2^^^H\r"])
def test_message_needs_exactly_one_retired_patient(mpi, mrg):
    assert send(A40.replace("MRG|OLD1^^^H\r", mrg)).startswith("MSA|AR|M1|")
    assert mpi.call_count == 0


def test_message_sent_again_after_success_asks_nothing(mpi):
    """Else it would reopen a pair that a person has marked as different."""
    assert send().startswith("MSA|AA|")
    assert send().startswith("MSA|AA|")
    assert mpi.call_count == 1


def test_message_sent_again_after_a_lost_answer(mpi):
    answer = mpi.return_value
    mpi.mock(side_effect=httpx.ReadTimeout("lost"))
    assert send().startswith("MSA|AE|")
    mpi.mock(side_effect=None, return_value=answer)
    assert send().startswith("MSA|AA|")
