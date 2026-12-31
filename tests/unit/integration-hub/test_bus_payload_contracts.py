"""Payload-contract tests — the hub's lab bus events.

Pins the EXACT field set each event carries so publisher ↔ consumer
drift fails CI instead of surfacing at runtime. Consumer-side readers
of these contracts: the hl7 bus consumer (``_handle_lab_result_ready``)
and the analytics bus consumer.

Contracts pinned here:

  lab_order.routed    worker._sync_orders   → {omrs_id, oe_id}
  lab_result.ready    worker._sync_results  → {oe_id, subject, version}

imaging_order.routed, which the RIS reads, is pinned in test_order_routing.py.

If a field changes here, update the publisher(s), the consumers, and
``openhis.service.json`` ``bus.publishes`` together.
"""
from __future__ import annotations

import json
from pathlib import Path

HUB_PATH = str(
    Path(__file__).parent.parent.parent.parent / "services" / "integration-hub"
)
MANIFEST_PATH = Path(HUB_PATH) / "openhis.service.json"


# ── the contracts ───────────────────────────────────────────────────────────

LAB_ORDER_ROUTED_FIELDS = {"omrs_id", "oe_id"}
LAB_RESULT_READY_FIELDS = {"oe_id", "subject", "version"}


# ── worker (OpenMRS → OpenELIS poll path) ───────────────────────────────────


class TestWorkerLabOrderRouted:
    def test_lab_order_routed_exact_field_set(self, world, start):
        hub = start()
        hub.poll()
        (payload,) = [p for t, p in hub.published if t == "lab_order.routed"]
        assert set(payload) == LAB_ORDER_ROUTED_FIELDS, (
            "worker lab_order.routed payload drifted — update the "
            "consumer contracts before changing this"
        )
        assert payload["omrs_id"] == "ORDER-1"


class TestWorkerLabResultReady:
    def test_lab_result_ready_exact_field_set(self, world, start):
        hub = start()
        hub.poll()
        (payload,) = [p for t, p in hub.published if t == "lab_result.ready"]
        assert set(payload) == LAB_RESULT_READY_FIELDS, (
            "lab_result.ready payload drifted — the hl7 "
            "_handle_lab_result_ready reads oe_id, the ai-controller all three"
        )
        # Both are ids of OpenELIS: subscribers read the report back there.
        assert payload == {"oe_id": "LAB-1", "subject": "Patient/oe-9", "version": "obs-1/1"}


def test_manifest_declares_all_published_lab_topics():
    """Every lab topic published by worker.py is in bus.publishes."""
    manifest = json.loads(MANIFEST_PATH.read_text())
    publishes = set(manifest["bus"]["publishes"])
    expected = {
        "lab_order.routed",
        "imaging_order.routed",
        "imaging_order.stopped",
        "lab_result.ready",
    }
    missing = expected - publishes
    assert not missing, (
        f"openhis.service.json bus.publishes is missing {sorted(missing)}"
    )
