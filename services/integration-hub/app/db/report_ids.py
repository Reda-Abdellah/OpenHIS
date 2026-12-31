"""
Id of a report in the system that made it → its id in OpenMRS.

OpenMRS chooses the id of what it creates and keeps no external identifier on
a DiagnosticReport, so the hub has to remember which one is which in order to
update a report (addendum, repeated event) instead of filing a second one.
"<RIS report id>/text" is the Observation holding a conclusion too long for it,
"oe/<OpenELIS report id>" a laboratory report, "oe/<result id>/<version>" its value,
"ai/<job id>" the Observation of an AI result, "hl7/<message>/<n>" a result received by HL7.
"""
import aiosqlite

from app.config import AUDIT_DB_PATH
from app.db import write_lock

_SCHEMA = """
CREATE TABLE IF NOT EXISTS report_ids (
    ris_id     TEXT PRIMARY KEY,
    openmrs_id TEXT NOT NULL
)
"""


async def get(ris_id: str) -> str | None:
    async with write_lock, aiosqlite.connect(AUDIT_DB_PATH) as db:
        await db.execute(_SCHEMA)
        cur = await db.execute(
            "SELECT openmrs_id FROM report_ids WHERE ris_id=?", (ris_id,))
        row = await cur.fetchone()
        return row[0] if row else None


async def with_prefix(prefix: str) -> dict[str, str]:
    async with write_lock, aiosqlite.connect(AUDIT_DB_PATH) as db:
        await db.execute(_SCHEMA)
        cur = await db.execute(
            "SELECT ris_id, openmrs_id FROM report_ids WHERE substr(ris_id, 1, ?)=?",
            (len(prefix), prefix))
        return dict(await cur.fetchall())


async def is_linked(openmrs_id: str) -> bool:
    async with write_lock, aiosqlite.connect(AUDIT_DB_PATH) as db:
        await db.execute(_SCHEMA)
        cur = await db.execute(
            "SELECT 1 FROM report_ids WHERE openmrs_id=?", (openmrs_id,))
        return await cur.fetchone() is not None


async def put(ris_id: str, openmrs_id: str) -> None:
    async with write_lock, aiosqlite.connect(AUDIT_DB_PATH) as db:
        await db.execute(_SCHEMA)
        await db.execute(
            "INSERT OR REPLACE INTO report_ids VALUES (?,?)", (ris_id, openmrs_id))
        await db.commit()
