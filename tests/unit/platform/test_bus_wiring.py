"""The bus must reach its subscribers and never drop events silently."""
import json
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[3]


@pytest.mark.parametrize("service,profile,event", [
    # It subscribes to every event, but had no REDIS_URL: it counted none.
    ("analytics", "analytics", "*"),
    ("ris", "imaging", "imaging_order.routed"),
])
def test_subscriber_is_connected_to_the_bus(service, profile, event):
    manifest = json.loads((REPO_ROOT / f"services/{service}/openhis.service.json").read_text())
    assert manifest["bus"]["subscribes"] == [event]
    services = yaml.safe_load((REPO_ROOT / f"compose/profiles/{profile}.yml").read_text())["services"]
    base = yaml.safe_load((REPO_ROOT / "compose/base.yml").read_text())["services"]
    assert services[service]["environment"]["REDIS_URL"] == base["mpi"]["environment"]["REDIS_URL"]


def test_redis_never_evicts_the_event_stream():
    """The whole stream is one key: any eviction policy can delete it at once."""
    conf = (REPO_ROOT / "infra/redis/redis.conf").read_text().splitlines()
    assert "maxmemory-policy noeviction" in conf
