"""
The page of the RIS says who the patient is, and shows what its API gives (DEF-109).

The page runs for real, in Node, with a pretend document; the answers come from the API.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).parents[3] / "services/ris/static/index.html"

DOCUMENT = """
const elements = {};
const tabs = {};
const tab = (name) => ({ ...element(), dataset: { tab: name }, addEventListener: (_, click) => { tabs[name] = click; } });
const element = () => ({ value: '', style: {}, innerHTML: '', textContent: '', dataset: {},
  classList: { add() {}, remove() {} }, addEventListener() {} });
globalThis.window = globalThis;
globalThis.print = () => {};
globalThis.document = { getElementById: (id) => elements[id] ??= element(), 
  querySelectorAll: (what) => what === '.tab' ? ['patients', 'reports'].map(tab) : [],
  querySelector: () => element() };
globalThis.openhisSession = { ready: Promise.resolve({ token: 't', tokenParsed: {} }), renew: async () => {} };
globalThis.setInterval = () => {};
globalThis.fetch = async (url) => {
  const known = url in answers;
  return { ok: known, status: known ? 200 : 404, json: async () => answers[url] ?? { detail: url } };
};
const later = () => new Promise((resolve) => setTimeout(resolve, 20));
"""


@pytest.fixture
def show(client):
    """Function that runs a scenario in the page; returns the HTML of an element."""
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    script = re.findall(r"<script>(.*?)</script>", PAGE.read_text(), re.S)[-1]

    def run(scenario: str, element: str) -> str:
        paths = ["patients", "worklist?", "reports", "orders/1", "reports/order/1"]
        answers = {f"api/{p}": r.json() for p in paths if (r := client.get(f"/api/{p}")).is_success}
        body = (f"const answers = {json.dumps(answers)};\n{DOCUMENT}\n{script}\n(async () => {{ await later();"
                f"{scenario}; await later(); console.log(elements[{json.dumps(element)}].innerHTML); }})();")
        done = subprocess.run(["node", "-e", body], capture_output=True, text=True, timeout=20)
        assert done.returncode == 0, done.stderr
        return done.stdout
    return run


@pytest.fixture
def seen(client):
    """An order and its final report."""
    pid = client.post("/api/patients", json={
        "mrn": "HOSP-7", "patient_name": "Awa Diallo", "birth_date": "1985-05-05", "sex": "F"}).json()["id"]
    order = client.post("/api/orders", json={"patient_id": pid, "modality": "CT"}).json()
    client.post("/api/reports", json={"order_id": order["id"], "impression": "Normal.", "status": "FINAL"})


@pytest.mark.parametrize("scenario,element", [
    ("0", "worklist-wrap"),
    ("tabs.patients()", "patients-wrap"),
    ("tabs.patients()", "om-patient"),
    ("tabs.reports()", "reports-wrap"),
    ("await openReportModal(1)", "report-modal-body"),
    ("await openReportModal(1); printReport()", "print-area"),
])
def test_the_hospital_number_is_beside_the_name(show, seen, scenario, element):
    html = show(scenario, element)
    assert "Awa Diallo" in html and "HOSP-7" in html


@pytest.mark.parametrize("scenario,element", [
    ("await openReportModal(1)", "report-modal-body"),
    ("await openReportModal(1); printReport()", "print-area"),
])
def test_a_report_says_which_patient_it_is_about(show, seen, scenario, element):
    html = show(scenario, element)
    assert "1985-05-05" in html and re.search(r"\bF\b", html)


@pytest.mark.parametrize("status,label", [("COMPLETED", "s-completed"), ("CANCELLED", "s-cancelled")])
def test_the_report_window_shows_the_status_of_the_order(client, show, order, status, label):
    client.patch(f"/api/orders/{order['id']}", json={"status": status})
    assert label in show("await openReportModal(1)", "report-modal-body")


def test_the_page_calls_only_what_the_api_has(client):
    """Its button "Sync from Orthanc" called a route that never existed."""
    routes = {re.sub(r"\{\w+\}", "x", path) for path in client.app.openapi()["paths"]}
    called = {re.sub(r"\$\{.*?\}", "x", path).split("?")[0] for path in
              re.findall(r"\bapi\([`']([^`']*)[`']", PAGE.read_text())}
    assert called and {f"/api{p}x" if p.endswith("/") else f"/api{p}" for p in called} <= routes
