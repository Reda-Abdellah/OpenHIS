"""The bus must reach its subscribers and never drop events silently."""
import json
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[3]


@pytest.mark.parametrize("service,profile,events", [
    # It subscribes to every event, but had no REDIS_URL: it counted none.
    ("analytics", "analytics", ["*"]),
    ("ris", "imaging", ["imaging_order.routed", "imaging_order.stopped", "patient.corrected"]),
    # Without it, its rules on laboratory results never ran (DEF-041).
    ("ai-controller", "imaging", ["lab_result.ready", "patient.synced", "dicom.stored"]),
])
def test_subscriber_is_connected_to_the_bus(service, profile, events):
    manifest = json.loads((REPO_ROOT / f"services/{service}/openhis.service.json").read_text())
    assert manifest["bus"]["subscribes"] == events
    services = yaml.safe_load((REPO_ROOT / f"compose/profiles/{profile}.yml").read_text())["services"]
    base = yaml.safe_load((REPO_ROOT / "compose/base.yml").read_text())["services"]
    assert services[service]["environment"]["REDIS_URL"] == base["mpi"]["environment"]["REDIS_URL"]


def test_redis_never_evicts_the_event_stream():
    """The whole stream is one key: any eviction policy can delete it at once."""
    conf = (REPO_ROOT / "infra/redis/redis.conf").read_text().splitlines()
    assert "maxmemory-policy noeviction" in conf
