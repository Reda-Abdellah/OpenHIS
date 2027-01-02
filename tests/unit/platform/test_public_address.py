"""
DEF-047: one public address, OPENHIS_PUBLIC_URL, for everything a browser opens.

- `opm init` asks for it, `opm set-address` changes it, and both refuse an
  address on which browsers cannot sign in.
- Compose, the OpenMRS and OpenELIS sign-in settings and nginx all follow it.
- The Keycloak realm holds no address: it is imported once, and could not follow.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import infra_render
import nginx_gen
import opm

REPO_ROOT = Path(__file__).parents[3]
ALL_PROFILES = ["emr", "laboratory", "erp", "imaging", "analytics"]
SITE = "https://his.example.org"


@pytest.fixture(autouse=True)
def _no_address_from_the_shell(monkeypatch):
    monkeypatch.delenv("OPENHIS_PUBLIC_URL", raising=False)


def _service(path: str, name: str) -> dict:
    return yaml.safe_load((REPO_ROOT / "compose" / path).read_text())["services"][name]


# ── The address itself ───────────────────────────────────────────────────────

@pytest.mark.parametrize("typed,expected", [
    (None, "http://localhost"),
    ("", "http://localhost"),
    ("localhost", "http://localhost"),
    ("http://localhost/", "http://localhost"),
    ("https://HIS.example.org/", SITE),
    ("his.example.org", SITE),
    ("192.168.1.10", "https://192.168.1.10"),
])
def test_address_is_normalised(typed, expected):
    assert infra_render.public_url(typed) == expected


@pytest.mark.parametrize("typed", [
    "http://192.168.1.10",              # browsers disable crypto.subtle: no PKCE sign-in
    "http://his.example.org",
    "https://his.example.org:8443",     # nginx and the applications drop the port
    "https://his.example.org/openhis",
    "https://his.example.org;evil",
    "ftp://his.example.org",
])
def test_address_that_cannot_work_is_refused(typed):
    with pytest.raises(infra_render.InfraRenderError):
        infra_render.public_url(typed)


# ── Everything follows it ────────────────────────────────────────────────────

@pytest.mark.parametrize("path,name,variable,suffix", [
    ("base.yml", "keycloak", "KC_HOSTNAME", "/keycloak"),
    ("profiles/erp.yml", "odoo-init", "OPENHIS_PUBLIC_URL", ""),
])
def test_services_follow_the_public_address(path, name, variable, suffix):
    value = _service(path, name)["environment"][variable]
    assert value == "${OPENHIS_PUBLIC_URL:-http://localhost}" + suffix


@pytest.mark.parametrize("path,name", [
    ("base.yml", "nginx"),
    ("profiles/emr.yml", "openmrs"),
    ("profiles/laboratory.yml", "openelis"),
])
def test_a_new_address_recreates_the_containers_that_read_rendered_files(path, name):
    """Compose does not notice that the content of a mounted file changed."""
    assert "OPENHIS_PUBLIC_URL" in _service(path, name)["environment"]


def test_sign_in_settings_follow_the_public_address(tmp_path):
    context = {**infra_render.DEV_DEFAULTS, "OPENHIS_PUBLIC_URL": SITE}
    infra_render.render_templates(context, out_root=tmp_path)
    openmrs = (tmp_path / "openmrs/oauth2.properties").read_text()
    openelis = (tmp_path / "openelis/extra.properties").read_text()
    assert f"\nuserAuthorizationUri={SITE}/keycloak/realms/openhis/" in openmrs
    assert f"\nredirectUri={SITE}/openmrs/oauth2login" in openmrs
    assert f"\norg.itech.login.oauth.config={SITE}/keycloak/realms/openhis\n" in openelis
    # Server to server: never through the public address.
    assert "\naccessTokenUri=http://keycloak:8080/" in openmrs
    assert "\norg.openelisglobal.fhirstore.uri=http://localhost/oe-fhir-store/fhir/" in openelis


def test_an_env_file_without_the_address_still_renders(tmp_path):
    infra_render.render_templates(infra_render.DEV_DEFAULTS, out_root=tmp_path)
    assert "redirectUri=http://localhost/openmrs/" in (tmp_path / "openmrs/oauth2.properties").read_text()


def test_realm_holds_no_address(tmp_path):
    """Keycloak completes a redirect that starts with / with its public address."""
    infra_render.render_templates(infra_render.DEV_DEFAULTS, out_root=tmp_path)
    realm = json.loads((tmp_path / "keycloak/openhis-realm.json").read_text())
    for client in realm["clients"]:
        for uri in client.get("redirectUris", []):
            assert uri.startswith("/") and not uri.startswith("//"), client["clientId"]
        assert set(client.get("webOrigins", [])) <= {"+"}, client["clientId"]


def test_odoo_exchanges_the_code_for_the_address_it_was_asked_on():
    source = (REPO_ROOT / "infra/odoo/addons/openhis_auth/controllers.py").read_text()
    assert "http://localhost" not in source
    assert "http://localhost" not in re.sub(
        r'"OPENHIS_PUBLIC_URL", "http://localhost"', "",
        (REPO_ROOT / "infra/odoo/setup_oidc.py").read_text())


# ── nginx ────────────────────────────────────────────────────────────────────

def test_nginx_has_no_https_by_default(tmp_path):
    conf = nginx_gen.render(ALL_PROFILES, tmp_path / "nginx.conf")
    assert "443 ssl" not in conf and "ssl_certificate" not in conf and "return 301" not in conf


def _redirected(conf: str, url: str) -> bool:
    body = re.search(r'map "\$public_scheme://\$host" \$other_address \{(.*?)\}', conf, re.S)[1]
    served = dict(line.rstrip(";").split() for line in map(str.strip, body.splitlines()) if line)
    return served.get(url, served["default"]) == "1"


def test_nginx_serves_https_on_the_public_address_only(tmp_path):
    conf = nginx_gen.render(ALL_PROFILES, tmp_path / "nginx.conf", public_url=SITE)
    assert re.search(r"^\s*listen 443 ssl;", conf, re.M)
    assert f"if ($other_address) {{ return 301 {SITE}$request_uri; }}" in conf
    assert not _redirected(conf, SITE)
    assert _redirected(conf, "http://his.example.org")
    assert _redirected(conf, "https://192.168.1.10")
    # OpenELIS, `opm` and `make e2e` use it from the server itself.
    assert not _redirected(conf, "http://localhost")
    assert not _redirected(conf, "http://nginx")        # the check of the admin service (DEF-132)


def test_the_log_of_nginx_does_not_say_who_is_searched(tmp_path):
    """DEF-131: /openmrs/ws/rest/v1/patient?q=Durand, and the page that asks for it."""
    conf = nginx_gen.render(ALL_PROFILES, tmp_path / "nginx.conf")
    [log] = re.findall(r"log_format without_query (.*?);", conf, re.S)
    assert re.findall(r"access_log .*", conf) == ["access_log /var/log/nginx/access.log without_query;"]
    assert "$address" in log and not re.search(r"\$(request|request_uri|args|query_string|http_referer)\b", log)


def test_applications_know_the_scheme_the_browser_used(tmp_path):
    """Behind a load balancer nginx itself is reached over http."""
    for url in ("http://localhost", SITE):
        conf = nginx_gen.render(ALL_PROFILES, tmp_path / "nginx.conf", public_url=url)
        assert not re.search(r"X-Forwarded-Proto\s+\$scheme;", conf)
        assert not re.search(r"X-Forwarded-Port\s+80;", conf)


@pytest.mark.parametrize("path, upstream", [
    ("/bed-board/", "bed-board:8099; } location / { return 200;"), ("/x { return 200; } location /y", "x:80"),
    ("bed-board", "bed-board:8099"), ("/bed-board/", "bed-board")])
def test_the_routes_of_an_added_profile_are_checked(tmp_path, monkeypatch, path, upstream):
    routes = [{"path": "/bed-board/", "upstream": "bed-board:8099"}]
    monkeypatch.setattr(nginx_gen, "get_all_profiles", lambda: {"beds": {"nginx_routes": routes}})
    assert "location /bed-board/ {" in nginx_gen.render(["beds"], tmp_path / "nginx.conf")
    routes[0] = {"path": path, "upstream": upstream}
    with pytest.raises(ValueError, match="beds"):
        nginx_gen.render(["beds"], tmp_path / "nginx.conf")


def test_openmrs_uses_the_scheme_nginx_gives():
    """Else it asks Keycloak to come back on http://, which Keycloak refuses."""
    openmrs = _service("profiles/emr.yml", "openmrs")
    assert openmrs["environment"]["OMRS_TRUSTED_PROXIES"] == "*.*.*.*"
    assert "ports" not in openmrs  # else anyone could send the headers nginx sends


def test_nginx_can_read_the_certificate():
    nginx = _service("base.yml", "nginx")
    assert "../infra/ssl:/etc/nginx/ssl:ro" in nginx["volumes"]
    # Not published unless asked for: something else may already use port 443.
    assert "${OPENHIS_HTTPS_PORT:-127.0.0.1:}:443" in nginx["ports"]
    # Docker would create a missing directory as root, and `opm` could not write in it.
    assert (REPO_ROOT / "infra/ssl/.gitkeep").exists()


# ── OpenELIS ─────────────────────────────────────────────────────────────────

def test_openelis_reads_the_sign_in_settings_inside_the_docker_network():
    """It would otherwise call the public address while starting, and never
    start if the name, the certificate or a firewall is in the way."""
    source = REPO_ROOT / "infra/openelis/ClientRegistrations.java"
    assert 'INTERNAL = "http://keycloak:8080"' in source.read_text()
    assert b"http://keycloak:8080" in source.with_suffix(".class").read_bytes()
    _replaces_a_class_of_openelis("ClientRegistrations")


def _replaces_a_class_of_openelis(name: str) -> None:
    mount = f"/opt/patches/{name}.class"
    assert f"../infra/openelis/{name}.class:{mount}:ro" in (
        _service("profiles/laboratory.yml", "openelis")["volumes"])
    descriptor = (REPO_ROOT / "infra/openelis/Catalina/localhost/OpenELIS-Global.xml").read_text()
    # A DirResourceSet stops OpenELIS: Hibernate then looks for its entities there.
    assert re.search(rf'<PreResources className="[\w.]+\.FileResourceSet"\s+base="{mount}"\s+'
                     rf'webAppMount="/WEB-INF/classes/[\w/]+/{name}\.class"', descriptor)


def test_openelis_reads_a_birth_date_in_the_order_of_the_site():
    """DEF-114: 2 January became 1 February on its pages, and stayed so once saved."""
    _replaces_a_class_of_openelis("DateUtil")
    source = REPO_ROOT / "infra/openelis/DateUtil.java"
    assert "isDayFirst(siteLocale)" in source.read_text()
    assert b"isDayFirst" in source.with_suffix(".class").read_bytes()


def test_openelis_keeps_what_its_fhir_store_has_not_received():
    """DEF-115: a result validated while the store was starting never reached OpenMRS."""
    _replaces_a_class_of_openelis("FhirPersistanceServiceImpl")
    source = REPO_ROOT / "infra/openelis/FhirPersistanceServiceImpl.java"
    assert source.read_text().count("send(transactionBundle)") == 4, "every write waits its turn"
    code = source.with_suffix(".class").read_bytes()
    assert b"clinlims.fhir_waiting" in code
    assert b"ifStoreAnswers" in code, "a result of an OpenMRS order is kept too"
    nginx = (REPO_ROOT / "infra/nginx/nginx.conf.j2").read_text()
    route = nginx.split("location /oe-fhir-store/ {")[1].split("}")[0]
    assert "client_max_body_size 50m;" in route and "proxy_connect_timeout 5s;" in route


# ── opm init / opm set-address ───────────────────────────────────────────────

needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl missing")


def _init(tmp_path, *args):
    return CliRunner().invoke(opm.cli, [
        "init", "--non-interactive", "--output-dir", str(tmp_path), *args])


@needs_openssl
@pytest.mark.parametrize("address,san", [
    (SITE, "DNS:his.example.org"), ("https://192.168.1.10", "IP Address:192.168.1.10")])
def test_init_prepares_an_https_address(tmp_path, address, san):
    result = _init(tmp_path, "--public-url", address)
    assert result.exit_code == 0, result.output
    env = opm._read_env(tmp_path / ".env")
    assert env["OPENHIS_PUBLIC_URL"] == address
    assert env["OPENHIS_HTTPS_PORT"] == "443"
    assert address in (tmp_path / "infra/openmrs/oauth2.properties").read_text()
    text = subprocess.run(["openssl", "x509", "-noout", "-text", "-in", tmp_path / "infra/ssl/tls.crt"],
                          capture_output=True, text=True, check=True).stdout
    assert san in text
    assert (tmp_path / "infra/ssl/tls.key").stat().st_mode & 0o077 == 0


def test_init_defaults_to_this_computer_only(tmp_path):
    assert _init(tmp_path).exit_code == 0
    env = opm._read_env(tmp_path / ".env")
    assert env["OPENHIS_PUBLIC_URL"] == "http://localhost"
    assert not env["OPENHIS_HTTPS_PORT"]
    assert not (tmp_path / "infra/ssl/tls.key").exists()


def test_init_refuses_plain_http_and_writes_nothing(tmp_path):
    result = _init(tmp_path, "--public-url", "http://192.168.1.10")
    assert result.exit_code == 1
    assert "https://" in result.output
    assert not (tmp_path / ".env").exists()


@needs_openssl
def test_init_again_keeps_the_address(tmp_path):
    _init(tmp_path, "--public-url", SITE)
    _init(tmp_path)
    assert opm._read_env(tmp_path / ".env")["OPENHIS_PUBLIC_URL"] == SITE


@pytest.fixture
def site(tmp_path, monkeypatch):
    """An installed site: a .env with secrets, everything written under tmp_path."""
    assert _init(tmp_path).exit_code == 0
    written = {}
    monkeypatch.setattr(opm, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(opm, "SSL_DIR", tmp_path / "infra/ssl")
    monkeypatch.setattr(opm, "nginx_render", lambda profiles, public_url: written.update(nginx=public_url))
    monkeypatch.setattr(opm, "render_templates",
                        lambda env: written.update(infra=env["OPENHIS_PUBLIC_URL"]) or [])
    monkeypatch.setattr(opm, "reload_nginx", lambda: True)
    return tmp_path, written


@needs_openssl
def test_set_address_changes_the_address_and_no_secret(site):
    tmp_path, written = site
    before = opm._read_env(tmp_path / ".env")
    result = CliRunner().invoke(opm.cli, ["set-address", "his.example.org"])
    assert result.exit_code == 0, result.output
    after = opm._read_env(tmp_path / ".env")
    assert {k for k in after if after[k] != before.get(k)} == {"OPENHIS_PUBLIC_URL", "OPENHIS_HTTPS_PORT"}
    assert written == {"nginx": SITE, "infra": SITE}
    assert (tmp_path / "infra/ssl/tls.crt").exists()


@needs_openssl
def test_set_address_never_replaces_a_certificate(site):
    tmp_path, _ = site
    CliRunner().invoke(opm.cli, ["set-address", SITE])
    key = (tmp_path / "infra/ssl/tls.key").read_bytes()
    result = CliRunner().invoke(opm.cli, ["set-address", "https://other.example.org"])
    assert result.exit_code == 0
    assert (tmp_path / "infra/ssl/tls.key").read_bytes() == key
    assert "WARNING" in result.output and "other.example.org" in result.output


def test_set_address_refuses_plain_http_and_changes_nothing(site):
    tmp_path, written = site
    before = (tmp_path / ".env").read_text()
    result = CliRunner().invoke(opm.cli, ["set-address", "http://192.168.1.10"])
    assert result.exit_code == 1
    assert (tmp_path / ".env").read_text() == before and written == {}


@needs_openssl
def test_enabling_a_profile_keeps_https(site):
    tmp_path, written = site
    CliRunner().invoke(opm.cli, ["set-address", SITE])
    written.clear()
    opm._set_profiles(["emr"])
    CliRunner().invoke(opm.cli, ["enable", "laboratory", "--no-start"])
    assert written["nginx"] == SITE
    written.clear()
    CliRunner().invoke(opm.cli, ["nginx", "--no-reload"])
    assert written["nginx"] == SITE
