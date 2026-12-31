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


async def after_merge(observation_id: str, patient_id: str) -> str:
    """Id of an Observation we have filed, in the record of this patient: another one
    since OpenMRS merged the patient it was about."""
    for found in await openmrs.find_merged_observations(observation_id, patient_id):
        if not await report_ids.is_linked(found):
            return found
    return observation_id


async def lab_report(resource: dict) -> str:
    return await _once(resource, await openmrs.find_same_lab_reports(resource))
