"""
Modules that were installed but not usable: the DICOM viewer was a blank page
(DEF-062), OpenELIS stayed on a raw text after the sign-in (DEF-063) and was
reported healthy when it was dead (DEF-064), Odoo stayed without its sign-in when
its database took long to create (DEF-067) and gave the staff no rights (DEF-066).
"""
import contextlib
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import nginx_gen

REPO_ROOT = Path(__file__).parents[3]


def _laboratory() -> dict:
    profile = REPO_ROOT / "compose" / "profiles" / "laboratory.yml"
    return yaml.safe_load(profile.read_text())["services"]


@pytest.fixture(scope="module")
def ohif_files(tmp_path_factory) -> re.Pattern:
    """The nginx route of the files that OHIF asks for at the root of the site."""
    conf = nginx_gen.render(["imaging"], output=tmp_path_factory.mktemp("nginx") / "nginx.conf")
    (route,) = re.findall(r"location ~ (\S+) \{\s+proxy_pass http://ohif;", conf)
    return re.compile(route)


@pytest.mark.parametrize("path", [
    # names taken from the pinned image
    "/app-config.js", "/init-service-worker.js", "/app.bundle.css", "/app.bundle.e875c12d.js",
    "/lib-react.bundle.2e25d0d6.js", "/lib-router.bundle.7ba2b612.js", "/1334.bundle.4632d13e.js",
    "/171.bundle.css", "/compute.bundle.16aa2d7b.js", "/histogram-worker.bundle.29bcdbf6.js",
    "/polySeg.bundle.9242d769.js", "/assets/favicon-32x32.png", "/ort/ort-wasm-simd-threaded.wasm",
    "/dicom-microscopy-viewer/dicomMicroscopyViewer.min.js",
])
def test_the_viewer_gets_all_its_files(ohif_files, path):
    assert ohif_files.search(path)


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/admin/app.bundle.js", "/openmrs/spa/assets/x.js",
    "/sw.js",  # a service worker at the root would control every application
])
def test_the_viewer_gets_nothing_else(ohif_files, path):
    assert not ohif_files.search(path)


def test_openelis_opens_its_home_page_after_the_sign_in():
    source = (REPO_ROOT / "infra/openelis/CustomSSOAuthenticationSuccessHandler.java").read_text()
    end_of_sign_in = source.split("} else if (oauthLogin) {")[1].split("} else {")[0]
    assert 'sendRedirect(request, response, "/Home")' in end_of_sign_in
    portal = (REPO_ROOT / "infra/portal/index.html").read_text()
    assert 'href="/OpenELIS-Global/Home"' in portal
    assert 'href="/OpenELIS-Global/"' not in portal  # shows the login page to signed-in users


def test_a_dead_openelis_is_not_healthy():
    """It redirects every request, which `curl -f` accepts."""
    check = _laboratory()["openelis"]["healthcheck"]["test"]
    assert check == ["CMD-SHELL",
                     "curl -s http://127.0.0.1:8080/OpenELIS-Global/health | grep -q '\"UP\"'"]


def test_openelis_init_fails_without_the_account():
    sql = (REPO_ROOT / "infra/openelis/init/10-admin-password.sql").read_text()
    assert "RAISE EXCEPTION" in sql


@pytest.fixture
def setup_oidc():
    spec = importlib.util.spec_from_file_location("setup_oidc", REPO_ROOT / "infra/odoo/setup_oidc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_odoo_has_time_to_create_its_database(setup_oidc, monkeypatch):
    """37 seconds on a busy workstation; the script gave up after 30 (DEF-067)."""
    def three_minutes(request, timeout):
        if timeout < 180:
            raise TimeoutError("timed out")
        return contextlib.nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(setup_oidc.urllib.request, "urlopen", three_minutes)
    assert setup_oidc.create_database(SimpleNamespace(list=lambda: ["postgres"]))


def test_odoo_has_the_inventory_and_no_public_sign_up(setup_oidc, monkeypatch):
    """auth_oauth lets anyone create an account on /web/signup, without Keycloak (DEF-066)."""
    modules, params = set(), {}

    def execute_kw(db, uid, password, model, method, args, kwargs):
        if model == "ir.module.module":
            if method == "button_immediate_install":
                modules.update(args[0])
                if args[0] == ["auth_oauth"]:
                    params["auth_signup.invitation_scope"] = "b2c"
                return True
            name = args[0][0][2]
            return [] if len(args[0]) == 2 and name not in modules else [name]
        if model == "ir.config_parameter" and method == "search":
            return [args[0][0][2]] if args[0][0][2] in params else []
        if model == "ir.config_parameter":
            key, values = (args[0][0], args[1]) if method == "write" else (args[0]["key"], args[0])
            params[key] = values["value"]
        return []

    odoo = SimpleNamespace(list=lambda: ["odoo"], authenticate=lambda *_: 2, execute_kw=execute_kw)
    monkeypatch.setattr(setup_oidc.xmlrpc.client, "ServerProxy", lambda url: odoo)
    monkeypatch.setattr(setup_oidc, "wait_for_odoo", lambda: True)
    setup_oidc.main()
    assert modules == {"auth_oauth", "stock"}
    assert params["auth_signup.invitation_scope"] == "b2b"
