"""
ADT^A40 patient merge through the MPI (DEF-021).

The MPI only lets an administrator merge, and the hl7 service account is not
one: until that is decided, a merge is refused by the MPI. The point of these
tests is that the sender and the operator see it.
"""
import asyncio
import json

import httpx
import pytest

MPI = "http://mpi:8007"
A40 = (
    "MSH|^~\\&|EHR|H|OPENHIS|H|20260101080000||ADT^A40^ADT_A39|M1|P|2.5\r"
    "PID|1||NEW1^^^H||DOE^Jane||19800101|F\r"
    "MRG|OLD1^^^H\r"
)


class FakeMPI:
    """The three MPI routes the merge uses, with the access hl7-sa would need."""

    def __init__(self, mock):
        self.patients = {
            "id-new": {"mrn": "NEW1", "status": "active", "merged_into": None},
            "id-old": {"mrn": "OLD1", "status": "active", "merged_into": None},
        }
        self.search = mock.get(url__startswith=f"{MPI}/fhir/Patient").mock(side_effect=self._search)
        self.merge = mock.post(url__regex=rf"{MPI}/api/patients/(?P<pid>[^/]+)/merge").mock(
            side_effect=self._merge)
        mock.get(url__regex=rf"{MPI}/api/patients/(?P<pid>[^/]+)$").mock(side_effect=self._read)

    def _search(self, request):
        found = [{"resource": {"resourceType": "Patient", "id": pid}}
                 for pid, p in self.patients.items()
                 if p["mrn"] == request.url.params["identifier"] and p["status"] == "active"]
        return httpx.Response(200, json={"resourceType": "Bundle", "entry": found})

    def _read(self, request, pid):
        return httpx.Response(200, json={"id": pid, **self.patients[pid]})

    def _merge(self, request, pid):
        self.apply(pid, json.loads(request.content)["merge_id"])
        return httpx.Response(200, json={"id": pid})

    def apply(self, survivor, retired):
        self.patients[retired].update(status="merged", merged_into=survivor)


@pytest.fixture
def mpi(openmrs):
    return FakeMPI(openmrs)


def send(message: str = A40) -> str:
    from handlers import dispatch
    ack = asyncio.run(dispatch(message))
    return next(s for s in ack.split("\r") if s.startswith("MSA"))


def row() -> dict:
    from database import get_db
    with get_db() as db:
        (only,) = db.execute("SELECT * FROM messages").fetchall()
    return dict(only)


def test_merge_uses_the_mpi_route_with_master_ids(mpi, bus):
    assert send().startswith("MSA|AA|M1|")
    request = mpi.merge.calls.last.request
    assert request.url.path == "/api/patients/id-new/merge"     # survivor: PID-3
    assert json.loads(request.content)["merge_id"] == "id-old"  # retired: MRG-1
    assert request.headers["authorization"] == "Bearer t"
    ((event, payload),) = bus()
    assert event == "patient.merged"
    assert (payload["surviving_mrn"], payload["deprecated_mrn"]) == ("NEW1", "OLD1")
    # OpenMRS does not know these patients: visible on the stored message.
    assert row()["status"] == "processed"
    assert "not in OpenMRS" in row()["error_msg"]


def test_refused_merge_is_not_accepted(mpi, bus):
    mpi.merge.mock(return_value=httpx.Response(403, json={"detail": "Insufficient role"}))
    assert send().startswith("MSA|AE|M1|Merge refused by the MPI")
    assert row()["status"] == "error"
    assert "needs an administrator" in row()["error_msg"]
    assert bus() == []


@pytest.mark.parametrize("unknown,segment", [("id-new", "PID-3"), ("id-old", "MRG-1")])
def test_unknown_patient_is_reported(mpi, bus, unknown, segment):
    del mpi.patients[unknown]
    assert send().startswith("MSA|AE|M1|")
    assert segment in row()["error_msg"]
    assert mpi.merge.call_count == 0
    assert bus() == []


def test_mpi_down_is_reported(mpi, bus):
    mpi.search.mock(side_effect=httpx.ConnectError("refused"))
    assert send().startswith("MSA|AE|M1|MPI unreachable")
    assert row()["status"] == "error"
    assert bus() == []


def test_message_without_retired_patient_is_refused(mpi, bus):
    assert send(A40.replace("MRG|OLD1^^^H\r", "")).startswith("MSA|AR|M1|")
    assert mpi.search.call_count == 0


class TestRetransmission:
    def test_after_success(self, mpi, bus):
        assert send().startswith("MSA|AA|")
        assert send().startswith("MSA|AA|")
        assert mpi.merge.call_count == 1
        assert len(bus()) == 1

    def test_merge_applied_but_not_published(self, mpi, bus):
        bus.server.connected = False
        assert send().startswith("MSA|AE|")
        bus.server.connected = True
        assert send().startswith("MSA|AA|")
        assert mpi.merge.call_count == 1
        assert len(bus()) == 1

    def test_merge_applied_but_answer_lost(self, mpi, bus):
        def applied_then_lost(request, pid):
            mpi.apply(pid, "id-old")
            raise httpx.ReadTimeout("lost")
        mpi.merge.mock(side_effect=applied_then_lost)
        assert send().startswith("MSA|AE|")
        assert send().startswith("MSA|AA|")

    def test_merge_done_by_an_administrator_after_a_refusal(self, mpi, bus):
        mpi.merge.mock(return_value=httpx.Response(403))
        assert send().startswith("MSA|AE|")
        mpi.apply("id-new", "id-old")
        assert send().startswith("MSA|AA|")
        assert len(bus()) == 1

    def test_retired_patient_merged_elsewhere_is_not_accepted(self, mpi, bus):
        mpi.merge.mock(return_value=httpx.Response(403))
        send()
        mpi.apply("id-other", "id-old")
        assert send().startswith("MSA|AE|")
        assert bus() == []
