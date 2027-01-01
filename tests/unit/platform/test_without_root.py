"""T-24: no program of ours runs with the account of root. S6.6 looks at the real containers."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
START = ROOT / "libs" / "openhis_sdk" / "without-root.sh"


@pytest.mark.parametrize("dockerfile", sorted(ROOT.glob("services/*/Dockerfile")),
                         ids=lambda f: f.parent.name)
def test_a_service_gives_up_the_rights_of_root(dockerfile):
    lines = dockerfile.read_text().splitlines()
    assert lines.index('ENTRYPOINT ["/openhis_sdk/without-root.sh"]') > lines.index(
        "COPY libs/openhis_sdk /openhis_sdk")


def test_docker_can_execute_the_script():
    assert START.stat().st_mode & 0o111 == 0o111


@pytest.mark.parametrize("dockerfile", sorted(ROOT.glob("pipelines/*/Dockerfile")),
                         ids=lambda f: f.parent.name)
def test_a_pipeline_never_has_them(dockerfile):
    assert "USER 10001" in dockerfile.read_text().splitlines()
