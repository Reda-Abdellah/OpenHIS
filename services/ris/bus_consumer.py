"""
bus_consumer — imaging orders of OpenMRS → RIS worklist.

The integration-hub reads the orders in OpenMRS and publishes them as
imaging_order.routed. The bus can deliver an event several times: an order
already taken in is left as it is.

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


async def consume_loop() -> None:
    """Main consumer loop — runs until the task is cancelled."""
    await BusConsumer(
        redis_url=REDIS_URL,
        group="ris",
        consumer="ris-1",
        handlers={"imaging_order.routed": _handle_imaging_order},
    ).run()
