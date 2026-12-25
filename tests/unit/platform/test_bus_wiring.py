"""The bus must reach its subscribers and never drop events silently."""
import json
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[3]


def test_analytics_is_connected_to_the_bus():
    """It subscribes to every event, but had no REDIS_URL: it counted none."""
    manifest = json.loads((REPO_ROOT / "services/analytics/openhis.service.json").read_text())
    assert manifest["bus"]["subscribes"] == ["*"]
    services = yaml.safe_load((REPO_ROOT / "compose/profiles/analytics.yml").read_text())["services"]
    base = yaml.safe_load((REPO_ROOT / "compose/base.yml").read_text())["services"]
    assert services["analytics"]["environment"]["REDIS_URL"] == base["mpi"]["environment"]["REDIS_URL"]


def test_redis_never_evicts_the_event_stream():
    """The whole stream is one key: any eviction policy can delete it at once."""
    conf = (REPO_ROOT / "infra/redis/redis.conf").read_text().splitlines()
    assert "maxmemory-policy noeviction" in conf
