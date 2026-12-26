"""
The pages keep their access while they are open, and the DICOM viewer and Orthanc
Explorer never show an empty list of studies in place of an error (DEF-068).

The scripts run for real, in Node, with a pretend page and a pretend Keycloak.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[3]
SESSION = REPO_ROOT / "infra/portal/session.js"
VIEWER = REPO_ROOT / "infra/ohif/app-config.js"
EXPLORER = REPO_ROOT / "infra/orthanc/orthanc-errors.js"
OVER = "Your session is over. Copy any unsaved text before you reload the page."

PAGE = """
const shown = [], cookies = [], ticks = [], keycloak = { renewed: true, expired: false };
globalThis.window = globalThis;
globalThis.location = { protocol: 'https:', href: 'https://his/x' };
globalThis.setInterval = (f) => ticks.push(f);
globalThis.Keycloak = class {
  constructor(options) { this.options = options; }
  async init() {
    if (keycloak.refused) throw undefined;
    this.token = 'first'; this.loginRequired = true;
  }
  async updateToken() {
    if (keycloak.over) { this.token = undefined; throw true; }
    if (keycloak.unreachable) throw true;
    this.token = 'second'; return keycloak.renewed;
  }
  isTokenExpired() { return keycloak.expired; }
};
const element = () => ({ style: {}, setAttribute() {},
  append(...parts) { this.text = parts[0]; } });
let failure;
globalThis.jQuery = () => ({ ajaxError: (handler) => { failure = handler; } });
globalThis.document = {
  set cookie(value) { cookies.push(value); },
  getElementById: () => shown.length ? {} : null,
  createElement: element, addEventListener() {},
  body: { append: (bar) => shown.push(bar.text ?? bar.textContent) },
  // A script that the page adds: run it, then tell the page.
  head: { append(script) {
    if (keycloak.down && script.src.startsWith('/keycloak/')) return setTimeout(script.onerror);
    if (script.src === '/session.js') (0, eval)(process.env.SESSION);
    setTimeout(script.onload);
  } },
};
const result = async (value) => console.log(JSON.stringify({ shown, cookies, value: await value }));
"""


@pytest.fixture()
def run():
    if not shutil.which("node"):
        pytest.skip("Node is not installed")

    def _run(script: Path, scenario: str) -> dict:
        body = f"{PAGE}\n{script.read_text()}\n(async () => {{ {scenario} }})();"
        done = subprocess.run(["node", "--unhandled-rejections=warn", "-e", body],
                              capture_output=True, text=True, timeout=20,
                              env={**os.environ, "SESSION": SESSION.read_text()})
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.splitlines()[-1])

    return _run


def test_the_token_is_renewed_while_the_page_is_open(run):
    out = run(SESSION, "await openhisSession.ready; await ticks[0](); result()")
    assert [c.split(";")[0] for c in out["cookies"]] == ["openhis_token=first", "openhis_token=second"]
    assert all(c.endswith("; Secure") for c in out["cookies"])
    assert out["shown"] == []


@pytest.mark.parametrize("keycloak, message", [
    ("over = true", [OVER]),
    ("unreachable = true", []),  # the token is still valid: the next try may succeed
    ("unreachable = keycloak.expired = true",
     [OVER]),
])
def test_the_user_is_told_when_the_session_ends(run, keycloak, message):
    out = run(SESSION, f"await openhisSession.ready; keycloak.{keycloak};"
                       "await ticks[0](); await ticks[0](); result()")
    assert out["shown"] == message
    assert len(out["cookies"]) == 1


def test_the_viewer_waits_for_the_sign_in(run):
    out = run(VIEWER, "const settings = await window.config();"
                      "result([settings.dataSources.length, window.config.routerBasename])")
    assert out["cookies"] and out["shown"] == []
    assert out["value"] == [1, "/ohif/"]


@pytest.mark.parametrize("keycloak, message", [
    ("down = true", "The sign-in service does not answer."),
    ("refused = true", "The sign-in has failed."),
])
def test_the_viewer_says_that_the_sign_in_failed(run, keycloak, message):
    out = run(VIEWER, f"keycloak.{keycloak}; await window.config(); result()")
    assert out["shown"] == [message]


@pytest.mark.parametrize("status, message", [
    (401, "Your session is over: the images cannot be read."),
    (403, "Your account is not allowed to see the images."),
    (502, "The image server does not answer. What you see may be incomplete."),
    (0, "The image server does not answer. What you see may be incomplete."),
    (404, None),  # the viewer has its own page for a study that does not exist
])
def test_the_viewer_never_hides_a_failure(run, status, message):
    out = run(VIEWER, "const settings = await window.config();"
                      f"settings.httpErrorHandler({{ status: {status} }}); result()")
    assert out["shown"] == ([message] if message else [])


@pytest.mark.parametrize("answer, message", [
    ("status: 401", "Your session is over: open the OpenHIS portal to sign in, then reload this "
                    "page. What you see may be incomplete."),
    ("status: 403", "Your account is not allowed to see the images. What you see may be incomplete."),
    ("status: 502", "Orthanc does not answer. What you see may be incomplete."),
    ("status: 0, statusText: 'error'", "Orthanc does not answer. What you see may be incomplete."),
    ("status: 0, statusText: 'abort'", None),
    ("status: 200, statusText: 'parsererror'", None),
    ("status: 404", None),
])
def test_orthanc_explorer_never_hides_a_failure(run, answer, message):
    out = run(EXPLORER, f"failure({{}}, {{ {answer} }}); result()")
    assert out["shown"] == ([message] if message else [])


def _staff_pages() -> dict:
    pages = {p.parent.parent.name: p.read_text()
             for p in (REPO_ROOT / "services").glob("*/static/index.html")}
    del pages["patient-portal"]  # patients have a sign-in of their own
    return pages


def test_every_staff_page_keeps_its_session():
    """RIS, MPI and admin signed the user out after 5 minutes (DEF-070)."""
    pages = _staff_pages()
    assert {"admin", "ai-controller", "analytics", "hl7", "mpi", "ris", "simulator"} == {*pages}
    pages["portal"] = (REPO_ROOT / "infra/portal/index.html").read_text()
    for name, page in pages.items():
        assert '<script src="/session.js"></script>' in page.split("</head>")[0], name
        assert "openhisSession" in page.split("</head>")[1], name
        assert "openid-connect" not in page and "localStorage" not in page, f"{name}: own sign-in"
    base = yaml.safe_load((REPO_ROOT / "compose/base.yml").read_text())
    served = [v.split(":")[1] for v in base["services"]["nginx"]["volumes"]]
    assert {"/usr/share/nginx/html/session.js", "/usr/share/nginx/html/orthanc-errors.js"} <= {*served}


@pytest.fixture(params=["admin", "mpi", "ris"])
def api_script(request, tmp_path) -> Path:
    """session.js, then the api() function of one page."""
    (api,) = re.findall(r"^async function api\(.*?^(?:}|  return r\.json\(\);})$",
                        _staff_pages()[request.param], re.M | re.S)
    script = tmp_path / "api.js"
    script.write_text(f"{SESSION.read_text()}\nconst BASE = '/';\nlet _kc;\n{api}")
    return script


def test_a_request_uses_a_fresh_token(run, api_script):
    """Even when the token has expired while the computer slept."""
    out = run(api_script, "_kc = await openhisSession.ready; let sent;"
                          "globalThis.fetch = async (url, { headers }) => {"
                          "  sent = headers.Authorization; return { ok: true, json() {} }; };"
                          "await api('/x', { method: 'PUT' }); result(sent)")
    assert out["value"] == "Bearer second"


def test_the_page_stays_when_the_session_is_over(run, api_script):
    """A report being written in the RIS was lost."""
    out = run(api_script, "_kc = await openhisSession.ready; keycloak.over = true;"
                          "globalThis.fetch = async () => ({ ok: false, status: 401 });"
                          "result(await api('/x').catch((e) => e.message))")
    assert (out["value"], out["shown"]) == (OVER, [OVER])
