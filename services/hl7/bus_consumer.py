"""
bus_consumer — HL7 subscriber for the openhis:events Redis stream.

Listens for ``lab_result.ready``: OpenELIS validated or corrected a result. It is
queued for the software of the site (results_out), if there is one.

Consumption goes through the SDK BusConsumer: entries are acked only
after successful handling; poison entries land on openhis:events:dlq
after max_delivery attempts (see docs/adr/0005-bus-dead-letter-semantics.md).

Consumer group: hl7
Consumer name:  hl7-1
"""
import os

import results_out
from openhis_sdk.bus import BusConsumer

GROUP    = "hl7"
CONSUMER = "hl7-1"

REDIS_URL = os.environ.get("REDIS_URL", "")


async def _handle_lab_result_ready(payload: dict) -> None:
    """payload: {"oe_id": str, "subject": str}"""
    if results_out.ORU_MLLP_HOST:
        results_out.enqueue(payload["oe_id"])


_HANDLERS = {
    "lab_result.ready": _handle_lab_result_ready,
}


async def consume_loop() -> None:
    """Main consumer loop — runs until the task is cancelled."""
    consumer = BusConsumer(
        redis_url=REDIS_URL,
        group=GROUP,
        consumer=CONSUMER,
        handlers=_HANDLERS,
    )
    await consumer.run()
