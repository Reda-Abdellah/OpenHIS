"""
bus_consumer — imaging orders of OpenMRS → RIS worklist.

The integration-hub reads the orders in OpenMRS and publishes them as
imaging_order.routed, then as imaging_order.stopped when the clinician stops or
changes one. The bus can deliver an event several times: an order already taken
in is left as it is.

Consumer group: ris
Consumer name:  ris-1
"""
import logging
import os

from database import get_db
from openhis_sdk.bus import BusConsumer

log = logging.getLogger("ris.bus")

REDIS_URL: str = os.environ.get("REDIS_URL", "")


async def _handle_imaging_order(order: dict) -> None:
    """Payload: to_imaging_order_event() in the integration-hub.

    OpenMRS knows neither the modality, the body part nor the accession number:
    they stay empty until the radiology department gives them.
    """
    with get_db() as db:
        patient = db.execute("SELECT id FROM patients WHERE mrn=?", (order["mrn"],)).fetchone()
        patient_id = patient["id"] if patient else db.execute(
            "INSERT INTO patients (mrn, patient_name, birth_date, sex) VALUES (?,?,?,?)",
            (order["mrn"], order["patient_name"], order["birth_date"], order["sex"]),
        ).lastrowid
        added = db.execute(
            """INSERT INTO orders (openmrs_order_id, patient_id, modality, exam, priority,
                                   scheduled_date, requesting_physician, clinical_info)
               VALUES (?,?,'',?,?,?,?,?)
               ON CONFLICT (openmrs_order_id) DO NOTHING""",
            (order["omrs_id"], patient_id, order["exam"], order["priority"],
             order["scheduled_date"], order["requesting_physician"], order["clinical_info"]),
        ).rowcount
    log.info("OpenMRS order %s %s", order["omrs_id"], "added" if added else "already here")


async def _handle_order_stopped(event: dict) -> None:
    """Take the exam off the worklist, unless it is done or has a report."""
    with get_db() as db:
        order = db.execute(
            """SELECT o.id, o.status, r.id AS report_id FROM orders o
               LEFT JOIN reports r ON r.order_id = o.id WHERE o.openmrs_order_id=?""",
            (event["omrs_id"],)).fetchone()
        if not order:       # its own event failed: both come back later
            raise LookupError(f"OpenMRS order {event['omrs_id']} is not here yet")
        if order["status"] == "COMPLETED" or order["report_id"]:
            log.warning("OpenMRS order %s stopped, but its exam is done", event["omrs_id"])
            return
        db.execute("UPDATE orders SET status='CANCELLED', updated_at=datetime('now') WHERE id=?",
                   (order["id"],))
    log.info("OpenMRS order %s stopped", event["omrs_id"])


_SEX = {"male": "M", "female": "F", "other": "O"}      # as in the orders


async def _handle_patient_corrected(event: dict) -> None:
    """Someone corrected this patient in OpenMRS. Only those who have an order are here.
    The bus may deliver out of order: an older correction changes nothing."""
    born = event["birthdate"]
    with get_db() as db:
        changed = db.execute(
            """UPDATE patients SET patient_name=?, sex=coalesce(?, sex), corrected_at=?,
                      birth_date=CASE WHEN birth_date LIKE ? THEN birth_date ELSE ? END
               WHERE mrn=? AND mrn<>'' AND coalesce(corrected_at, 0) <= ?""",
            # OpenMRS may only know the year: less than what is here.
            (event["full_name"] or event["mrn"], _SEX.get(event["sex"]), event["at"],
             f"{born or ''}%", born, event["mrn"], event["at"])).rowcount
    log.info("Patient %s of OpenMRS: %d corrected", event["omrs_id"], changed)


async def consume_loop() -> None:
    """Main consumer loop — runs until the task is cancelled."""
    await BusConsumer(
        redis_url=REDIS_URL,
        group="ris",
        consumer="ris-1",
        handlers={"imaging_order.routed": _handle_imaging_order,
                  "imaging_order.stopped": _handle_order_stopped,
                  "patient.corrected": _handle_patient_corrected},
    ).run()
