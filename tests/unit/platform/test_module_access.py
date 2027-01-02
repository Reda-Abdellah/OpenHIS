"""
Modules that were installed but not usable: the DICOM viewer was a blank page
(DEF-062), OpenELIS stayed on a raw text after the sign-in (DEF-063) and was
reported healthy when it was dead (DEF-064), Odoo stayed without its sign-in when
its database took long to create (DEF-067) and gave the staff no rights (DEF-066).
Neither did OpenMRS and OpenELIS (DEF-074).
"""
import contextlib
import importlib.util
import re
import urllib.parse
import subprocess
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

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


def test_odoo_is_created_without_its_demonstration_data(setup_oidc, monkeypatch):
    """DEF-104: Odoo takes any text for a yes, "false" too."""
    sent = []
    monkeypatch.setattr(setup_oidc.urllib.request, "urlopen", lambda request, timeout: (
        sent.append(request.data.decode()) or contextlib.nullcontext(SimpleNamespace(status=200))))
    assert setup_oidc.create_database(SimpleNamespace(list=lambda: []))
    assert not dict(urllib.parse.parse_qsl(sent[0])).get("demo")


def test_odoo_has_the_inventory_and_no_public_sign_up(setup_oidc, monkeypatch):
    """auth_oauth lets anyone create an account on /web/signup, without Keycloak (DEF-066).
    A site created before DEF-104 has the demonstration accounts, with public passwords."""
    modules, known, params, users = set(), {"stock"}, {}, {2: True, 6: True, 7: True}
    names = {"user_admin": 2, "user_demo": 6, "demo_user0": 7}

    def execute_kw(db, uid, password, model, method, args, kwargs):
        if model == "ir.module.module":
            if method == "update_list":     # a converted database does not know our module yet
                known.add("openhis_auth")
                return [0, 1]
            if method == "button_immediate_install":
                modules.update(args[0])
                if args[0] == ["openhis_auth"]:
                    params["auth_signup.invitation_scope"] = "b2c"
                return True
            name = args[0][0][2]
            return [] if name not in (modules if len(args[0]) == 2 else known) else [name]
        if model == "ir.config_parameter" and method == "search":
            return [args[0][0][2]] if args[0][0][2] in params else []
        if model == "ir.config_parameter":
            key, values = (args[0][0], args[1]) if method == "write" else (args[0]["key"], args[0])
            params[key] = values["value"]
        if model == "ir.model.data":
            wanted = next(value for field, _, value in args[0] if field == "name")
            return [{"id": 1, "res_id": names[name]} for name in wanted]
        if model == "res.users" and method == "write":
            users.update(dict.fromkeys(args[0], args[1]["active"]))
        return []

    odoo = SimpleNamespace(list=lambda: ["odoo"], authenticate=lambda *_: 2, execute_kw=execute_kw)
    monkeypatch.setattr(setup_oidc.xmlrpc.client, "ServerProxy", lambda url: odoo)
    monkeypatch.setattr(setup_oidc, "wait_for_odoo", lambda: True)
    setup_oidc.main()
    assert modules == {"openhis_auth", "stock"}
    assert params["auth_signup.invitation_scope"] == "b2b"
    assert users == {2: True, 6: False, 7: False}


# ── Rights in OpenELIS and OpenMRS (DEF-074) ─────────────────────────────────

SIGN_IN = REPO_ROOT / "infra/openelis/CustomSSOAuthenticationSuccessHandler.java"
STAFF_ROLES = (REPO_ROOT / "infra/openmrs/init/20-staff-roles.sql").read_text()


def _openelis_rights() -> dict[str, set[str]]:
    table = SIGN_IN.read_text().split("RIGHTS = Map.of(")[1].split(";")[0]
    return {role: set(re.findall(r'"openelis-([^"]+)"', rights))
            for role, rights in re.findall(r'"([a-z-]+)", List\.of\(([^)]*)\)', table)}


def test_openelis_rights_of_each_role():
    rights = _openelis_rights()
    laboratory = {f"{work}-AllLabUnits" for work in ("Reception", "Results", "Validation", "Reports")}
    assert set(rights) == {"admin", "lab-tech", "clinician"}
    assert rights["lab-tech"] == laboratory
    assert rights["clinician"] == {"Reports-AllLabUnits"}
    assert rights["admin"] >= laboratory | {"Global Administrator", "User Account Administrator"}


def test_openelis_runs_the_rights_of_the_source():
    """OpenELIS loads the .class file: compile it again after a change of the source."""
    compiled = SIGN_IN.with_suffix(".class").read_bytes()
    for role, rights in _openelis_rights().items():
        assert role.encode() in compiled
        for right in rights:
            assert f"openelis-{right}".encode() in compiled, right


def test_openmrs_takes_the_roles_from_keycloak():
    template = (REPO_ROOT / "infra/openmrs/oauth2.properties.j2").read_text()
    settings = dict(re.findall(r"^([\w.]+)=(.*)$", template, re.M))
    assert settings["openmrs.mapping.user.roles"] == "groups"
    assert "microprofile-jwt" in settings["scope"].split()     # this scope sends "groups"
    # with an address like name@hospital.local OpenMRS would refuse the user, and the roles
    assert "openmrs.mapping.user.email" not in settings


def test_an_openmrs_clinician_is_no_administrator():
    """Whoever can change users, roles, modules or settings can take every right."""
    given = STAFF_ROLES.split("SELECT 'clinician', privilege FROM privilege WHERE privilege IN (")[1]
    rights = set(re.findall(r"'([^']+)'", given.split(");")[0]))
    assert {"Add Patients", "Edit Encounters", "Add Orders", "Get Users"} <= rights
    assert {right for right in rights if right.startswith("Manage")} == {
        "Manage Appointments", "Manage Own Appointments", "Manage Queue Entries"}
    assert not [right for right in rights if right.startswith(("Purge", "Assign System", "Configure", "Upload"))
                or right.split(" ", 1)[0] in ("Add", "Edit", "Delete")
                and right.split(" ", 1)[1] in ("Users", "User Passwords", "HL7 Inbound Queue")]
    # the standard roles, like "Organizational: Doctor", have these rights
    parents = STAFF_ROLES.split("INTO role_role")[1].split(";")[0]
    assert "clinician" not in parents


def test_openmrs_init_applies_every_file(tmp_path):
    profile = yaml.safe_load((REPO_ROOT / "compose/profiles/emr.yml").read_text())["services"]
    command = profile["openmrs-init"]["entrypoint"][-1].replace("$$", "$")
    files = REPO_ROOT / "infra/openmrs/init"
    received = tmp_path / "received.sql"
    (tmp_path / "mysql").write_text(f"#!/bin/sh\ncat > {received}\n")
    (tmp_path / "mysql").chmod(0o755)
    subprocess.run(["sh", "-c", command.replace("/init/", f"{files}/")], check=True,
                   env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True)
    assert received.read_text() == "".join(f.read_text() for f in sorted(files.glob("*.sql")))


def test_openmrs_sign_in_passes_twice(tmp_path):
    """The first pass changes the roles, the second opens the session with them."""
    conf = nginx_gen.render(["emr"], output=tmp_path / "nginx.conf")
    back_from_keycloak, then = re.search(
        r'map \$arg_code \$openmrs_signed_in \{ default (\S+); "" (\S+); \}', conf).groups()
    assert then == "/openmrs/spa/home"
    assert f"location = {back_from_keycloak} {{\n            js_content openmrs.login_again;" in conf
    rule = re.search(r'proxy_redirect +"~([^"]+)" \$openmrs_signed_in;', conf)[1]
    for end in ("/openmrs/", "http://localhost/openmrs/", "https://his.example.org/openmrs/;jsessionid=1"):
        assert re.search(rule, end), end
    for other in ("/openmrs/login.htm", "http://localhost/keycloak/realms/openhis", "/openmrs/spa/home"):
        assert not re.search(rule, other), other


# ── Sessions of a deactivated user (DEF-075) ─────────────────────────────────

def test_openelis_has_the_page_that_ends_sessions():
    assert ("../infra/openelis/close-sessions.jsp:/opt/patches/close-sessions.jsp:ro"
            in _laboratory()["openelis"]["volumes"])
    context = ElementTree.parse(REPO_ROOT / "infra/openelis/Catalina/localhost/OpenELIS-Global.xml")
    page = context.find("Resources/PostResources").attrib
    assert (page["base"], page["webAppMount"]) == ("/opt/patches/close-sessions.jsp", "/close-sessions.jsp")


@pytest.mark.parametrize("app,checks", [
    ("openmrs", ['request.getHeader("Authorization") == null',      # not a link on another site
                 "!Context.hasPrivilege(PrivilegeConstants.EDIT_USERS)"]),
    ("openelis", ['!"POST".equals(request.getMethod())',
                  '!request.isUserInRole("USER_ACCOUNT_ADMINISTRATOR")']),
])
def test_only_an_administrator_ends_sessions(app, checks):
    page = (REPO_ROOT / f"infra/{app}/close-sessions.jsp").read_text()
    guard, work = page.split("response.sendError(403);")
    condition = guard.split("if (")[1]
    assert "&&" not in condition and all(check in condition for check in checks)
    assert "expire()" in work and "expire()" not in guard
