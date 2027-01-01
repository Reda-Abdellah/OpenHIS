"""scripts/check_support.py: nginx and MySQL had had no correction for eight months."""
import importlib.util
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

spec = importlib.util.spec_from_file_location("check_support", REPO_ROOT / "scripts/check_support.py")
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)

TODAY = date(2027, 1, 2)
CYCLES = [{"cycle": "1.31", "eol": False}, {"cycle": "1.30", "eol": "2027-06-30"},
          {"cycle": "1.3", "eol": "2013-01-01"}, {"cycle": "0.9", "eol": True}]


def test_it_knows_the_images_of_the_platform(tmp_path):
    (tmp_path / "compose/profiles").mkdir(parents=True)
    (tmp_path / "compose/profiles/a.yml").write_text(
        "    image: quay.io/keycloak/keycloak:26.8.4\n    image: hapiproject/hapi:v8.6.5-1\n"
        "    image: openhis/poc-ct:latest\n")
    (tmp_path / "infra/nginx").mkdir(parents=True)
    (tmp_path / "infra/nginx/Dockerfile").write_text("FROM nginx:1.30-alpine\n")
    assert support.images(tmp_path) == {("keycloak", "26.8.4"), ("hapi", "8.6.5"), ("nginx", "1.30")}
    assert {"nginx", "mysql", "postgres", "python", "redis"} <= {name for name, _ in support.images()}


def test_it_says_what_gets_no_correction():
    assert support.problem("1.30", CYCLES, TODAY) is None
    assert support.problem("1.30.9", CYCLES, TODAY) is None
    assert support.problem("1", CYCLES, TODAY) is None                     # the newest 1.x
    assert support.problem("1.30", CYCLES, date(2027, 4, 15))              # 90 days before
    assert support.problem("1.3", CYCLES, TODAY) == "no correction after 2013-01-01"
    assert support.problem("0.9", CYCLES, TODAY)
    assert support.problem("2.0", CYCLES, TODAY) == "unknown version"
