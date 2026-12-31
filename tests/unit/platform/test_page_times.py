"""The services store times in UTC; their pages show those of the computer (DEF-109).

A report signed at 23:30 in Paris was printed with 22:30, beside a local time.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SERVICES = Path(__file__).parents[3] / "services"

TIMES = {
    "2026-12-31 22:30:00": "2026-12-31 23:30",                  # SQLite
    "2026-12-31 22:30:00.123456+00": "2026-12-31 23:30",        # PostgreSQL
    "2026-12-31T22:30:00+00:00": "2026-12-31 23:30",
    "2026-12-31T23:30:00.000+0100": "2026-12-31 23:30",         # OpenMRS
    "2026-07-01T22:30:00Z": "2026-07-02 00:30",
    "2026-12-31": "2026-12-31",                                 # a day stays that day
}


@pytest.mark.parametrize("service,function", [
    ("admin", "fmtDate"), ("ai-controller", "fmtDate"), ("analytics", "fmtDate"), ("hl7", "fmtDate"),
    ("mpi", "fmtDate"), ("patient-portal", "fmtDate"), ("ris", "fmtDt")])
def test_a_page_shows_the_time_of_the_computer(service, function):
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    page = (SERVICES / service / "static/index.html").read_text()
    [source] = re.findall(rf"^function {function}\(s\)\{{.*?\}}$", page, re.S | re.M)
    out = subprocess.run(
        ["node", "-e", f"{source}\nconsole.log(JSON.stringify({json.dumps(list(TIMES))}.map({function})))"],
        capture_output=True, text=True, timeout=20, env={**os.environ, "TZ": "Europe/Paris"})
    assert out.returncode == 0, out.stderr
    assert dict(zip(TIMES, json.loads(out.stdout))) == TIMES
