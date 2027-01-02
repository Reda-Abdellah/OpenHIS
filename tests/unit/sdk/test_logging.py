"""DEF-131: the name, the birth date or the number of a patient who is searched is in the address
of the request, and was in the logs."""
import json
import os
import subprocess
import sys

import pytest

SEARCH = "/api/patients?q=D%C3%BCrand&birthdate=1978-04-15"


@pytest.fixture(params=["json", "text"])
def written(request):
    """What a service started by uvicorn writes when it runs this code."""
    def run(code: str) -> list[str]:
        start = ("import logging, logging.config, uvicorn.config\n"
                 "logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)\n"
                 "from openhis_sdk.logging import configure\nconfigure('mpi')\n")
        done = subprocess.run([sys.executable, "-c", start + code], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "DEV_MODE": "", "LOG_FORMAT": request.param,
                                   "PYTHONIOENCODING": "utf-8"})
        assert done.returncode == 0, done.stderr
        lines = (done.stdout + done.stderr).splitlines()
        return [json.loads(line) for line in lines] if request.param == "json" else lines
    return run


def message(line: str | dict) -> str:
    return line["message"] if isinstance(line, dict) else line


def test_the_requests_received(written):
    [line] = written(f"""logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "172.28.0.9:3", "GET", "{SEARCH}", "1.1", 200)""")
    assert message(line).endswith('172.28.0.9:3 - "GET /api/patients HTTP/1.1" 200')


def test_the_requests_sent_and_their_errors(written):
    text = str(written(f"""
import httpx
client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404)))
try:
    client.get("http://openmrs:8080{SEARCH}").raise_for_status()
except httpx.HTTPStatusError as exc:
    logging.getLogger("hub").warning("not read: %s", exc, exc_info=True)"""))
    assert "GET http://openmrs:8080/api/patients" in text and "404 Not Found" in text
    assert "rand" not in text and "1978" not in text


def test_letters_that_json_escapes(written):
    [line] = written('logging.getLogger("hub").info("GET /fhir/Patient?family=Dürand&given=Zoé failed")')
    assert message(line).endswith("GET /fhir/Patient failed")


def test_the_rest_stays(written):
    [line] = written('logging.getLogger("hub").info("Is it here? a=1, and/or there? 50/50")')
    assert message(line).endswith("Is it here? a=1, and/or there? 50/50")
