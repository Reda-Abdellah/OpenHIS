"""
Create in OpenMRS, once, what a retry may send again (DEF-102).

The hub can be cut off between the write of OpenMRS and the moment it knows of it:
the answer is lost, or the power is. OpenMRS chooses the ids and keeps none of ours,
so the same content is looked for first. Each caller then links the id it gets with
app.db.report_ids: what is linked belongs to another result, however alike.
"""
from app.db import report_ids
from app.services import openmrs


async def _once(resource: dict, same: list[str]) -> str:
    for found in same:
        if not await report_ids.is_linked(found):
            return found
    return await openmrs.post_resource(resource)


async def observation(resource: dict) -> str:
    return await _once(resource, await openmrs.find_same_observations(resource))


async def lab_report(resource: dict) -> str:
    return await _once(resource, await openmrs.find_same_lab_reports(resource))
