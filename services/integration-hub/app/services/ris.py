"""
RIS client — read-only, with the hub's service-account token.

Raises when the call failed (adapter contract §6): an empty list means the RIS
answered and had nothing.
"""
import httpx
from openhis_sdk.identity import same_person

from app.services import demographics
from app.token import get_service_token

_RIS = "http://ris:8002/api"

# A draft is not for the patient. ADDENDUM is a final report corrected since.
_PUBLISHED = ("FINAL", "ADDENDUM")


def is_about(record: dict, patient: dict, has_number: bool = True) -> bool:
    """Is an order or a report of the RIS about this OpenMRS patient, who `has_number`: its
    MRN? Someone else may have it by now. When OpenMRS no longer has the order, it must be
    certain. A number that the patient only had before proves nothing: a namesake may have it."""
    one = {"lastname": record.get("patient_name"), "birthdate": record.get("birth_date")}
    other = demographics(patient)
    if not has_number:
        return all(same_person({**one, what: None}, {**other, what: None}) for what in ("birthdate", "lastname"))
    same = same_person(one, other)
    return same is True if record.get("openmrs_order_id") else same is not False


async def get_completed_orders(mrn: str) -> list[dict]:
    """Completed imaging orders filed under this MRN, each with its published
    report in `report` (None until there is one).

    Raises LookupError when the RIS answers with the record of somebody else.
    """
    hdrs = {"Authorization": f"Bearer {await get_service_token()}"}
    async with httpx.AsyncClient(timeout=8, headers=hdrs) as c:

        async def get(path: str, **params: str):
            r = await c.get(f"{_RIS}{path}", params=params)
            r.raise_for_status()
            return r.json()

        def check(record: dict) -> None:
            if record["mrn"] != mrn:
                raise LookupError("the RIS answered with the record of another patient")

        orders = await get("/orders", mrn=mrn, status="COMPLETED")
        for o in orders:
            check(o)
        for o in orders:
            o["report"] = None
            if o["report_status"] in _PUBLISHED:
                o["report"] = await get(f"/reports/order/{o['id']}")
                check(o["report"])
    return orders
