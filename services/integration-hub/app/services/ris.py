"""
RIS client — read-only, with the hub's service-account token.

Raises when the call failed (adapter contract §6): an empty list means the RIS
answered and had nothing.
"""
import httpx
from app.token import get_service_token

_RIS = "http://ris:8002/api"

# A draft is not for the patient. ADDENDUM is a final report corrected since.
_PUBLISHED = ("FINAL", "ADDENDUM")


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
