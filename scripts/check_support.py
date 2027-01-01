#!/usr/bin/env python3
"""Says which images of the platform get no security correction any more, or soon will not.

The dates come from https://endoflife.date. Run every Monday by .github/workflows/audit.yml.
"""
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICE = timedelta(days=90)
PRODUCTS = {"postgres": "postgresql"}       # its name on endoflife.date, when it is another one


def images(root: Path = ROOT) -> set[tuple[str, str]]:
    """(name, version) of each image that the platform runs or builds on."""
    files = [*(root / "compose").rglob("*.yml"), *root.glob("services/*/Dockerfile"),
             *root.glob("infra/*/Dockerfile"), *root.glob("pipelines/*/Dockerfile")]
    found = re.findall(r"^\s*(?:image:|FROM)\s+(?:\S+/)?([\w-]+):v?(\d[\d.]*)",
                       "\n".join(f.read_text() for f in files), re.M)
    return {(name, version.rstrip(".")) for name, version in found}


def problem(version: str, cycles: list[dict], today: date) -> str | None:
    """`cycles`: what endoflife.date answers, the newest first."""
    for c in cycles:
        # "26.8.4" belongs to the cycle "26.8"; "7" is the newest of the cycles "7.x".
        if f"{version}.".startswith(f"{c['cycle']}.") or c["cycle"].startswith(f"{version}."):
            end = c["eol"]
            if end is True or (end and date.fromisoformat(end) <= today + NOTICE):
                return f"no correction after {end}"
            return None
    return "unknown version"


def main() -> int:
    bad = 0
    for name, version in sorted(images()):
        url = f"https://endoflife.date/api/{PRODUCTS.get(name, name)}.json"
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                cycles = json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"?   {name} {version}: not followed by endoflife.date, look by hand")
            continue
        found = problem(version, cycles, datetime.now(timezone.utc).date())
        bad += bool(found)
        print(f"{'BAD' if found else 'ok '} {name} {version}{': ' + found if found else ''}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
