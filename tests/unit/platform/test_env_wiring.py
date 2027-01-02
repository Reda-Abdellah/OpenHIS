"""
The secrets written by `opm init` must reach the containers.

- Compose resolves `.env` next to the FIRST -f file (compose/base.yml), not in
  the working directory: compose/.env is a link to the repo-root .env.
- The shared Postgres init script must work for any POSTGRES_USER and give the
  mpi role the password the mpi service connects with.
- `opm demo-render` must not render a realm that contradicts an existing .env.
"""
import ast
import ipaddress
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import infra_render
import opm
import profile_engine

REPO_ROOT = Path(__file__).parents[3]
INIT_SH = REPO_ROOT / "infra" / "postgres" / "init-databases.sh"


def _base_service(name: str) -> dict:
    return yaml.safe_load((REPO_ROOT / "compose" / "base.yml").read_text())["services"][name]


def test_compose_reads_the_repo_root_env_file():
    link = REPO_ROOT / "compose" / ".env"
    assert link.is_symlink(), "compose/.env must be a link, never a copy holding secrets"
    assert os.readlink(link) == "../.env"


def test_mpi_role_gets_the_password_the_mpi_service_uses():
    default = "${MPI_DB_PASS:-mpi}"
    assert f"mpi:{default}@postgres" in _base_service("mpi")["environment"]["MPI_DATABASE_URL"]
    assert _base_service("postgres")["environment"]["MPI_DB_PASS"] == default
    script = INIT_SH.read_text()
    assert "$MPI_DB_PASS" in script
    assert "PASSWORD 'mpi'" not in script


def test_keycloak_role_gets_the_password_keycloak_uses():
    password = "${KEYCLOAK_DB_PASSWORD:-${POSTGRES_PASSWORD:-orthanc}}"      # not in the .env of 0.7
    assert _base_service("keycloak")["environment"]["KC_DB_PASSWORD"] == password
    for name in ("postgres", "postgres-init"):      # a new site, an existing one
        service = _base_service(name)
        assert service["environment"]["KEYCLOAK_DB_PASSWORD"] == password
        assert any("infra/postgres/init-databases.sh" in volume for volume in service["volumes"])


def test_postgres_is_healthy_only_when_the_other_containers_reach_it():
    """During its first start, it listens inside its own container only."""
    assert "pg_isready -h 127.0.0.1" in _base_service("postgres")["healthcheck"]["test"][1]


def test_init_script_does_not_assume_a_postgres_user_name():
    script = INIT_SH.read_text()
    assert "TO orthanc" not in script
    # psql defaults to a database named after the user, which does not exist
    # when POSTGRES_USER differs from POSTGRES_DB.
    assert script.count("psql -v ON_ERROR_STOP=1") == script.count("--dbname")


def test_demo_render_refuses_to_contradict_an_existing_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("RIS_KC_CLIENT_SECRET=a-secret-from-opm-init\n")
    monkeypatch.setattr(opm, "ENV_FILE", env_file)
    rendered = []
    monkeypatch.setattr(opm, "render_templates", lambda *a, **k: rendered.append(a) or [])

    result = CliRunner().invoke(opm.cli, ["demo-render"])

    assert result.exit_code == 1
    assert rendered == []
    assert "RIS_KC_CLIENT_SECRET" in result.output
    assert "a-secret-from-opm-init" not in result.output


def test_demo_render_accepts_an_env_with_the_demo_values(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENHIS_PROFILES=emr\n"
        f"RIS_KC_CLIENT_SECRET={infra_render.DEV_DEFAULTS['RIS_KC_CLIENT_SECRET']}\n"
    )
    monkeypatch.setattr(opm, "ENV_FILE", env_file)
    monkeypatch.setattr(opm, "render_templates", lambda *a, **k: [])

    assert CliRunner().invoke(opm.cli, ["demo-render"]).exit_code == 0


@pytest.mark.parametrize("before", [None, "OPENHIS_PROFILES=emr\n", "KEYCLOAK_ADMIN_PASSWORD=\n"])
def test_demo_render_gives_keycloak_a_password_of_its_own(tmp_path, monkeypatch, before):
    """T-23: Compose has no default for it, and the demo must start."""
    env_file = tmp_path / ".env"
    if before is not None:
        env_file.write_text(before)
    monkeypatch.setattr(opm, "ENV_FILE", env_file)
    monkeypatch.setattr(opm, "render_templates", lambda *a, **k: [])

    result = CliRunner().invoke(opm.cli, ["demo-render"])
    assert result.exit_code == 0, result.output
    env = opm._read_env(env_file)
    password = env.pop("KEYCLOAK_ADMIN_PASSWORD")
    assert opm._check_secret_strength(password)
    assert password not in result.output
    # nothing else: the values of .env.example would contradict the demo realm
    assert env == ({"OPENHIS_PROFILES": "emr"} if before and "PROFILES" in before else {})

    assert CliRunner().invoke(opm.cli, ["demo-render"]).exit_code == 0
    assert opm._read_env(env_file)["KEYCLOAK_ADMIN_PASSWORD"] == password


def test_env_example_offers_no_admin_password_that_works():
    """T-23: a copied .env.example must not open an application with a public password."""
    env = opm._read_env(REPO_ROOT / ".env.example")
    assert env["KEYCLOAK_ADMIN_PASSWORD"] == ""     # Compose refuses to start
    for key in ("ADMIN_PASS", "OPENMRS_PASSWORD", "OPENELIS_PASSWORD", "ODOO_ADMIN_PASS", "ODOO_MASTER_PASS"):
        assert env[key] == opm._CHANGEME_SENTINEL


@pytest.mark.parametrize("in_container, done", [("new", ["reload"]), ("old", ["restart"])])
def test_reload_nginx_makes_nginx_read_the_new_file(monkeypatch, tmp_path, in_container, done):
    """DEF-103: `git` replaces nginx.conf, and a running container keeps the old one: a reload
    said "ok" and changed nothing. Compose names the container openhis-nginx-1."""
    import nginx_gen
    (tmp_path / "nginx.conf").write_text("new")
    (tmp_path / "mounted.conf").write_text(in_container)
    monkeypatch.setattr(nginx_gen, "OUTPUT_PATH", tmp_path / "nginx.conf")
    run, calls = subprocess.run, []

    def docker(cmd, **kwargs):
        assert cmd[:4] == ["docker", "compose", "-f", "compose/base.yml"]
        assert kwargs["cwd"] == str(REPO_ROOT)
        if cmd[4:] == ["restart", "nginx"]:
            calls.append("restart")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        assert cmd[4:9] == ["exec", "-T", "nginx", "sh", "-c"]
        script = cmd[9].replace("/etc/nginx/nginx.conf", str(tmp_path / "mounted.conf"))
        result = run(["sh", "-c", script.replace("nginx -s", "echo")], **kwargs)
        calls.extend(result.stdout.split())
        return result

    monkeypatch.setattr(nginx_gen.subprocess, "run", docker)
    assert nginx_gen.reload_nginx() is True
    assert calls == done


def _profile_service(profile: str, name: str) -> dict:
    path = REPO_ROOT / "compose" / "profiles" / f"{profile}.yml"
    return yaml.safe_load(path.read_text())["services"][name]


def test_the_dashboard_gives_the_same_memory_estimates_as_opm():
    source = (REPO_ROOT / "services/admin/routers/platform.py").read_text()
    table = re.search(r"^_RAM_MB = (\{.*?^\})", source, re.M | re.S)[1]
    assert ast.literal_eval(table) == profile_engine.RAM_MB


def test_no_java_application_can_take_the_memory_of_the_server():
    """DEF-101: together they allowed themselves 145 % of it."""
    options = {
        "KEYCLOAK_MAX_HEAP": _base_service("keycloak")["environment"]["JAVA_OPTS_KC_HEAP"],
        "OPENMRS_MAX_HEAP": _profile_service("emr", "openmrs")["environment"]["OMRS_JAVA_MEMORY_OPTS"],
        "OPENELIS_MAX_HEAP": _profile_service("laboratory", "openelis")["environment"]["CATALINA_OPTS"],
        "OE_FHIR_STORE_MAX_HEAP":
            _profile_service("laboratory", "oe-fhir-store")["environment"]["JAVA_TOOL_OPTIONS"],
    }
    example = (REPO_ROOT / ".env.example").read_text()
    for name, value in options.items():
        limit = re.search(rf"-Xmx\${{{name}:-(\w+)}}", value)
        assert limit, name
        assert f"\n{name}={limit[1]}\n" in example
        # Keycloak's own start script has it.
        assert name == "KEYCLOAK_MAX_HEAP" or "-XX:+ExitOnOutOfMemoryError" in value
    # Outside of its limit, OpenMRS took 1.2 GB more after two hours.
    assert _profile_service("emr", "openmrs")["environment"]["MALLOC_ARENA_MAX"] == "2"


def test_openmrs_mounts_nothing_its_startup_rewrites():
    """The image rebuilds data/{modules,owa,configuration,frontend} and
    rewrites openmrs-runtime.properties on every start; a mount there stops it."""
    targets = [v.split(":")[1] for v in _profile_service("emr", "openmrs")["volumes"]]
    assert "/openmrs/distribution/openmrs_modules/oauth2login-1.5.0.omod" in targets
    for target in targets:
        assert not target.startswith((
            "/openmrs/data/modules", "/openmrs/data/owa", "/openmrs/data/configuration",
            "/openmrs/data/frontend", "/openmrs/data/openmrs-runtime.properties",
        )), target


def test_openelis_does_not_wait_for_a_probe_that_cannot_run():
    """The HAPI image has no shell or HTTP client: a healthcheck always fails."""
    assert "healthcheck" not in _profile_service("laboratory", "oe-fhir-store")
    waits = _profile_service("laboratory", "openelis")["depends_on"]
    assert waits["oe-fhir-store"]["condition"] == "service_started"


def test_machine_only_fhir_routes_refuse_the_docker_gateway(tmp_path):
    """DEF-057: Docker gives its gateway's address to IPv6 clients of the host."""
    import nginx_gen
    conf = nginx_gen.render(["emr", "laboratory"], tmp_path / "nginx.conf")

    def allowed(location: str, client: str) -> bool:
        block = conf.split(f"location {location} {{")[1].split("}")[0]
        for verb, who in re.findall(r"^\s*(allow|deny)\s+(\S+);", block, re.M):
            if who == "all" or ipaddress.ip_address(client) in ipaddress.ip_network(who):
                return verb == "allow"
        return True

    subnet = ipaddress.ip_network(yaml.safe_load(
        (REPO_ROOT / "compose" / "base.yml").read_text()
    )["networks"]["openhis-net"]["ipam"]["config"][0]["subnet"])
    for location in ("/oe-fhir-store/", "/openelis-fhir/"):
        assert allowed(location, str(subnet[19])), "OpenELIS needs this route"
        assert not allowed(location, str(subnet[1])), f"{location} is open to the host's network"
        assert not allowed(location, "192.168.1.20")


def _nginx_location(conf: str, address: str) -> str:
    """What is in the location that nginx chooses for this address."""
    blocks = re.findall(r"location (?:([~=]) )?(\S+)\s*\{(.*?)\}", conf, re.S)
    exact = [body for kind, path, body in blocks if kind == "=" and path == address]
    by_regex = [body for kind, path, body in blocks if kind == "~" and re.search(path, address)]
    by_prefix = [(len(path), body) for kind, path, body in blocks if not kind and address.startswith(path)]
    return (exact + by_regex + [max(by_prefix)[1]])[0]


@pytest.mark.parametrize("address", [
    "/web/login", "/auth_oauth/signin", "/websocket", "/mail/thread/messages", "/base_import/set_file",
    "/report/pdf/stock.report_deliveryslip/1", "/odoo", "/odoo/action-1", "/bus/websocket_worker_bundle", "/my", "/logo.png"])
def test_nginx_gives_odoo_all_that_its_pages_call(tmp_path, address):
    """DEF-135: for the history of a contact or a delivery slip, Odoo got the page of the portal."""
    import nginx_gen
    for profile, expected in (("erp", True), ("emr", False)):
        conf = nginx_gen.render([profile], tmp_path / "nginx.conf")
        assert ("http://odoo_be;" in _nginx_location(conf, address)) is expected


@pytest.mark.parametrize("address, limit", [
    ("/orthanc/instances", "2g"), ("/orthanc/dicom-web/studies", "2g"), ("/openmrs/ws/rest/v1/attachment", "50m"),
    ("/OpenELIS-Global/rest/importAnalyzer", "50m"), ("/web/binary/upload_attachment", "50m"),
    ("/mail/attachment/upload", "50m"), ("/base_import/set_file", "50m")])
def test_nginx_lets_the_files_of_the_applications_in(tmp_path, address, limit):
    """DEF-136: above 1 MB, nginx refused every file, so almost every X-ray."""
    import nginx_gen
    conf = nginx_gen.render(["emr", "laboratory", "erp", "imaging"], tmp_path / "nginx.conf")
    location = _nginx_location(conf, address)
    assert f"client_max_body_size {limit};" in location
    for check in re.findall(r"auth_request\s+(\S+);", location):    # nginx applies the limit there too
        assert "client_max_body_size 0;" in _nginx_location(conf, check)


def test_nginx_starts_without_its_upstreams(tmp_path):
    """A plain `server host:port;` makes nginx exit when the host is unknown."""
    import nginx_gen
    conf = nginx_gen.render(["emr", "laboratory", "erp", "imaging", "analytics"],
                            output=tmp_path / "nginx.conf")
    upstreams = [line for line in conf.splitlines() if line.strip().startswith("upstream ")]
    assert len(upstreams) == 17
    for line in upstreams:
        assert " resolve;" in line and "{ zone " in line, line
    # `resolve` in open-source nginx needs 1.27.3 or later.
    image = (REPO_ROOT / "infra" / "nginx" / "Dockerfile").read_text().split("FROM nginx:")[1]
    assert tuple(int(n) for n in image.split("-")[0].split(".")) >= (1, 28)


def test_openelis_finds_its_neighbours_whatever_starts_first():
    """Its Java reads a list of addresses, written when the container starts. DEF-092: the
    database that started later was never in it. nginx goes by the name of localhost: through
    the host gateway, a host firewall (ufw) blocks OIDC discovery."""
    def address(service: dict) -> str:
        return service["networks"]["openhis-net"]["ipv4_address"]

    assert _profile_service("laboratory", "openelis")["extra_hosts"] == [
        f"localhost:{address(_base_service('nginx'))}",
        f"keycloak:{address(_base_service('keycloak'))}",
        f"openelis-db:{address(_profile_service('laboratory', 'openelis-db'))}"]


@pytest.mark.parametrize("answer, healthy, ended", [
    ('{"status":"UP"} 200', True, False),
    ('{"status":"DOWN"} 503', False, False),
    (" 000", False, False),          # still starting
    (" 302", False, True),           # its application stopped, Tomcat goes on
])
def test_a_dead_openelis_is_started_again(tmp_path, answer, healthy, ended):
    (tmp_path / "curl").write_text(f"#!/bin/sh\nprintf '%s' '{answer}'\n")
    (tmp_path / "curl").chmod(0o755)
    script = (REPO_ROOT / "infra/openelis/healthcheck.sh").read_text()
    done = subprocess.run(
        ["bash", "-c", f"kill() {{ echo $* > {tmp_path}/killed; }}\n" + script],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, timeout=10)
    assert (done.returncode == 0) is healthy
    assert (tmp_path / "killed").exists() is ended
    service = _profile_service("laboratory", "openelis")
    assert service["healthcheck"]["test"] == ["CMD", "bash", "/healthcheck.sh"]
    assert service["restart"] == "unless-stopped"


@pytest.mark.parametrize("answers, healthy, ended", [
    ({"session": '{"authenticated":false}'}, True, False),
    ({"session": "NoClassDefFoundError: Could not initialize class RestConstants"}, False, True),
    ({"session": "HTTP Status 500: Unable to acquire JDBC Connection"}, False, False),      # the database is away
    ({"session": ""}, False, False),
    ({"session": '{"authenticated":false}', "started": None}, False, False),
    ({"session": '{"authenticated":false}', "oauth2login": None}, False, False),
])
def test_an_openmrs_without_its_rest_api_is_started_again(tmp_path, answers, healthy, ended):
    """DEF-134: Docker said that it was healthy, and nobody could sign in."""
    for page, answer in answers.items():
        if answer is not None:
            (tmp_path / page).write_text(answer)
    refused = " ".join(f"*/{page}) exit 22 ;;" for page, answer in answers.items() if answer is None)
    (tmp_path / "curl").write_text(f"""#!/bin/sh
for url; do :; done
case "$url" in {refused} */session) cat {tmp_path}/session ;; esac
""")
    (tmp_path / "curl").chmod(0o755)
    script = (REPO_ROOT / "infra/openmrs/healthcheck.sh").read_text()
    done = subprocess.run(
        ["bash", "-c", f"kill() {{ echo $* > {tmp_path}/killed; }}\n" + script],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, timeout=10)
    assert (done.returncode == 0) is healthy
    assert (tmp_path / "killed").exists() is ended
    service = _profile_service("emr", "openmrs")
    assert service["healthcheck"]["test"] == ["CMD", "bash", "/openhis/healthcheck.sh"]
    assert "../infra/openmrs/healthcheck.sh:/openhis/healthcheck.sh:ro" in service["volumes"]
    assert service["restart"] == "unless-stopped"


def test_openmrs_starts_without_fictitious_patients():
    """The image creates 50 of them on the first boot, in a real medical record."""
    source = "infra/openmrs/globalproperties-no-demo-patients.xml"
    assert "<value>0</value>" in (REPO_ROOT / source).read_text()
    emr = yaml.safe_load((REPO_ROOT / "compose/profiles/emr.yml").read_text())
    mounts = emr["services"]["openmrs"]["volumes"]
    assert any(m.startswith(f"../{source}:/openmrs/distribution/openmrs_config/") for m in mounts)


def test_third_party_images_cannot_change_by_themselves():
    """A moving tag (nightly, latest) broke OpenMRS and OpenELIS without any commit here."""
    moving = []
    for path in sorted((REPO_ROOT / "compose").rglob("*.yml")):
        for name, service in ((yaml.safe_load(path.read_text()) or {}).get("services") or {}).items():
            image = (service or {}).get("image", "")
            if not image or image.startswith("openhis/") or "@sha256:" in image:
                continue
            tag = image.rpartition("/")[2].partition(":")[2]
            if not any(c.isdigit() for c in tag):
                moving.append(f"{path.name}: {name} -> {image}")
    assert moving == []


def test_openelis_admin_gets_the_password_the_hub_uses():
    """The image ignores DEFAULT_PW: the public password stayed, and the hub got 401."""
    services = yaml.safe_load((REPO_ROOT / "compose/profiles/laboratory.yml").read_text())["services"]
    init = services["openelis-init"]
    assert init["environment"]["OPENELIS_PASSWORD"] == (
        _base_service("integration-hub")["environment"]["OPENELIS_PASSWORD"])
    assert init["image"] == services["openelis-db"]["image"]
    sql = (REPO_ROOT / "infra/openelis/init/10-admin-password.sql").read_text()
    assert "AND password = crypt('adminADMIN!', password)" in sql  # never a changed one


def test_the_master_password_of_odoo_comes_from_env(tmp_path):
    """DEF-103: it was "admin", written in this repository, whatever .env said."""
    config = REPO_ROOT / "infra/odoo/odoo.conf"
    assert not re.search(r"^admin_passwd", config.read_text(), re.M)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text('#!/bin/bash\necho "$1"; cat "$ODOO_RC"; stat -c %a "$ODOO_RC"\n')
    entrypoint.chmod(0o755)
    script = ((REPO_ROOT / "infra/odoo/start.sh").read_text().replace("/etc/odoo/odoo.conf", str(config))
              .replace("/entrypoint.sh", str(entrypoint)).replace("/tmp/odoo.conf", f"{tmp_path}/odoo.conf"))
    (tmp_path / "psql").write_text('#!/bin/bash\n')     # no database yet
    (tmp_path / "psql").chmod(0o755)
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True, env={
        **os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "ODOO_MASTER_PASS": "a%b$c#d"}).stdout.splitlines()
    assert out[0] == "odoo" and "proxy_mode = True" in out
    assert out[-2:] == ["admin_passwd = a%b$c#d", "600"]

    odoo, init = (_profile_service("erp", name) for name in ("odoo", "odoo-init"))
    assert odoo["command"] == ["bash", "/openhis/start.sh"]
    assert (odoo["environment"]["ODOO_MASTER_PASS"] == init["environment"]["ODOO_MASTER_PASS"]
            == "${ODOO_MASTER_PASS:?set it in .env}")


@pytest.mark.parametrize("database, starts", [("17", False), ("18", False), ("19", True), ("", True)])
def test_odoo_does_not_open_the_database_of_another_version(tmp_path, database, starts):
    """It would only say "Internal Server Error": the log must say what to do."""
    (tmp_path / "psql").write_text('#!/bin/bash\ncase "$*" in *pg_database*) echo 1 ;; *) echo "$DATABASE" ;; esac\n')
    (tmp_path / "sleep").write_text("#!/bin/bash\n")
    (tmp_path / "entrypoint.sh").write_text("#!/bin/bash\necho started\n")
    for program in ("psql", "sleep", "entrypoint.sh"):
        (tmp_path / program).chmod(0o755)
    script = ((REPO_ROOT / "infra/odoo/start.sh").read_text()
              .replace("/etc/odoo/odoo.conf", str(REPO_ROOT / "infra/odoo/odoo.conf"))
              .replace("/entrypoint.sh", f"{tmp_path}/entrypoint.sh").replace("/tmp/odoo.conf", f"{tmp_path}/odoo.conf"))
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={
        **os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "DATABASE": database, "ODOO_VERSION": "19.0"})
    assert (done.returncode == 0, "started" in done.stdout) == (starts, starts)
    assert starts or "make upgrade-odoo" in done.stderr
    image = _profile_service("erp", "odoo")["image"]
    target = re.search(r"^TARGET=(\d+)$", (REPO_ROOT / "scripts/upgrade-odoo.sh").read_text(), re.M)[1]
    assert image == f"odoo:{target}.0"


def test_only_nginx_is_open_to_other_computers():
    """Docker opens a published port whatever the firewall of the server says."""
    open_ports = {
        port for path in [REPO_ROOT / "compose/base.yml", *(REPO_ROOT / "compose/profiles").glob("*.yml")]
        for name, service in ((yaml.safe_load(path.read_text()) or {}).get("services") or {}).items()
        if name != "nginx" for port in service.get("ports", []) if "127.0.0.1:" not in port}
    assert open_ports == set()


def test_admin_gets_the_odoo_password_the_hub_uses():
    """Without it, the Odoo account of a deactivated user stays open (DEF-066)."""
    passwords = {_base_service(name)["environment"]["ODOO_ADMIN_PASS"]
                 for name in ("admin", "integration-hub")}
    assert passwords == {"${ODOO_ADMIN_PASS:-admin}"}


def test_the_hl7_port_of_the_site_is_kept_in_env():
    """DEF-079: a separate file opened it, that `make up` and `opm` did not know: the next
    `make up` cut off the HL7 senders. Without a value, only this computer reaches it."""
    published = {(path.name, port)
                 for path in (REPO_ROOT / "compose").rglob("*.yml")
                 for service in (yaml.safe_load(path.read_text()).get("services") or {}).values()
                 for port in (service or {}).get("ports", []) if port.endswith(":2575")}
    assert published == {("base.yml", "${OPENHIS_MLLP_PORT:-127.0.0.1:}:2575")}
    assert opm._read_env(REPO_ROOT / ".env.example")["OPENHIS_MLLP_PORT"] == ""


def test_openelis_results_survive_a_restart():
    """DEF-053: in memory, a restart left patients with no result, and no warning."""
    store = _profile_service("laboratory", "oe-fhir-store")
    db = _base_service("postgres")["environment"]
    assert store["environment"]["spring.datasource.url"] == "jdbc:postgresql://postgres:5432/hapi_fhir"
    assert store["environment"]["spring.datasource.username"] == db["POSTGRES_USER"]
    assert store["environment"]["spring.datasource.password"] == db["POSTGRES_PASSWORD"]
    assert store["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert "hapi_fhir" in (REPO_ROOT / "infra/postgres/init-databases.sh").read_text()


def test_openelis_imports_the_orders_the_hub_addresses_to_it():
    """DEF-060: OpenELIS ignores the orders addressed to another organisation, silently."""
    profile = yaml.safe_load((REPO_ROOT / "compose" / "profiles" / "laboratory.yml").read_text())
    openelis = profile["services"]["openelis"]
    adapter = (REPO_ROOT / "services/integration-hub/app/services/openelis.py").read_text()
    laboratory = re.search(r'^_LABORATORY = "(.+)"$', adapter, re.M)[1]
    options = openelis["environment"]["CATALINA_OPTS"].split()
    assert f"-Dorg.openelisglobal.remote.source.identifier=Organization/{laboratory}" in options
    assert any(o.startswith("-Dorg.openelisglobal.remote.source.uri=http") for o in options)
    # Without this setting, the entry form does not offer the imported orders.
    assert any(v.startswith("../infra/openelis/SystemConfiguration.properties:")
               for v in openelis["volumes"])
    settings = (REPO_ROOT / "infra/openelis/SystemConfiguration.properties").read_text()
    assert "ACCEPT_EXTERNAL_ORDERS=true" in settings.splitlines()


def test_openelis_keeps_the_link_to_openmrs():
    """DEF-083: its patient form empties the "ST" number, where the hub writes the link."""
    profile = yaml.safe_load((REPO_ROOT / "compose" / "profiles" / "laboratory.yml").read_text())
    scripts = {a for a in profile["services"]["openelis-init"]["entrypoint"] if a.endswith(".sql")}
    assert scripts == {f"/init/{f.name}" for f in (REPO_ROOT / "infra/openelis/init").iterdir()}
    assert {"/init/20-openmrs-link.sql", "/init/30-patient-contact.sql"} <= scripts      # DEF-113


def test_openelis_accepts_the_names_of_every_country_before_it_starts():
    """DEF-128: it reads its rule for names when it starts only, and the one of the image is
    for French names."""
    services = yaml.safe_load((REPO_ROOT / "compose/profiles/laboratory.yml").read_text())["services"]
    assert (services["openelis"]["depends_on"]["openelis-before-start"]["condition"]
            == "service_completed_successfully")
    script = services["openelis-before-start"]["entrypoint"][-1]
    assert set(re.findall(r"/before-start/(\S+)", script)) == {
        f.name for f in (REPO_ROOT / "infra/openelis/before-start").iterdir()}
    sql = (REPO_ROOT / "infra/openelis/before-start/names.sql").read_text()
    assert r"\p{L}\p{M}0-9" in sql
    assert "AND value = '.''a-zàâçéèêëîïôûùüÿñæœ -'" in sql      # never the choice of a site


def test_patient_portal_reads_the_laboratory_and_the_ris_through_the_hub():
    """DEF-043: it has no address, and no right, to reach them directly."""
    env = _profile_service("analytics", "patient-portal")["environment"]
    assert env["INTEGRATION_HUB_URL"] == "http://integration-hub:8012"
    assert not {"OPENELIS_URL", "RIS_URL"} & env.keys()


def test_analytics_reads_the_clinical_systems_through_the_hub_only():
    env = _profile_service("analytics", "analytics")["environment"]
    assert env["INTEGRATION_HUB_URL"] == "http://integration-hub:8012"
    assert not {"OPENMRS_URL", "OPENELIS_URL"} & env.keys()
    # All must agree with the Makefile on which modules this deployment runs: `:-` would
    # replace the empty value of a site with `base` alone.
    for name in ("integration-hub", "admin"):
        assert env["OPENHIS_PROFILES"] == _base_service(name)["environment"]["OPENHIS_PROFILES"]
    assert env["OPENHIS_PROFILES"] == "${OPENHIS_PROFILES-emr,laboratory,erp,imaging,analytics}"


def test_staff_pages_send_the_keycloak_token():
    """DEF-056: the API answers 401 to a page that forgets it, even to a signed-in user.

    /session.js gives it, and keeps it in the openhis_token cookie. Patients have
    their own session.
    """
    pages = {p.parent.parent.name: p.read_text()
             for p in (REPO_ROOT / "services").glob("*/static/index.html")}
    silent = [name for name, page in pages.items()
              if "fetch(" in page and name != "patient-portal"
              and "openhis_token=" not in page and "Bearer ${_kc.token}" not in page]
    assert silent == []


@pytest.mark.parametrize("answer,healthy", [(200, True), (404, False), (503, False), (None, False)])
def test_keycloak_is_healthy_only_when_the_realm_answers(answer, healthy):
    """DEF-071: a Keycloak that crashed on its realm was reported as healthy."""
    asked = []

    class Keycloak(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(answer)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Keycloak)
    if answer:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    else:
        server.server_close()   # nothing listens
    verb, *command = _base_service("keycloak")["healthcheck"]["test"]
    assert verb == "CMD"
    command[-1] = command[-1].replace("/8080", f"/{server.server_port}")
    result = subprocess.run(command, timeout=5, capture_output=True)
    if answer:
        server.shutdown()
        assert asked == ["/keycloak/realms/openhis"]
    assert (result.returncode == 0) is healthy


# ── settings that change something (DEF-089) ─────────────────────────────────

# For a service started outside Docker: a stack never runs without JWT validation.
_NOT_GIVEN_TO_THE_CONTAINERS = {"DEV_MODE"}


def test_every_setting_of_the_env_file_is_read():
    """A setting that nothing reads makes the site believe that it is protected."""
    compose = sorted((REPO_ROOT / "compose").glob("**/*.yml"))
    tools = [*(REPO_ROOT / "platform").glob("*.py"), *(REPO_ROOT / "scripts").iterdir(),
             REPO_ROOT / "Makefile"]
    given = "".join(f.read_text() for f in compose)
    read = "".join(f.read_text() for f in tools if f.is_file())
    settings = re.findall(r"^#?([A-Z][A-Z0-9_]+)=", (REPO_ROOT / ".env.example").read_text(), re.M)
    unread = {s for s in settings if f"${{{s}" not in given and not re.search(rf"\b{s}\b", read)}
    assert unread == _NOT_GIVEN_TO_THE_CONTAINERS


@pytest.mark.parametrize("page", ["security.md", "data-retention.md"])
def test_the_guides_only_name_settings_that_exist(page):
    text = (REPO_ROOT / "docs" / "explaining_the_project" / page).read_text()
    env = (REPO_ROOT / ".env.example").read_text()
    named = set(re.findall(r"`([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?:=[^`]*)?`", text))
    assert {s for s in named if s not in env} == set()


@pytest.mark.parametrize("profile, service", [
    ("base", "mpi"), ("base", "integration-hub"), ("base", "hl7"), ("base", "admin"),
    ("profiles/imaging", "ris"), ("profiles/imaging", "ai-controller"),
    ("profiles/analytics", "analytics"), ("profiles/analytics", "patient-portal"),
])
def test_the_logging_settings_reach_every_service(profile, service):
    compose = yaml.safe_load((REPO_ROOT / "compose" / f"{profile}.yml").read_text())
    environment = compose["services"][service]["environment"]
    assert environment["LOG_LEVEL"] == "${LOG_LEVEL:-INFO}"
    assert environment["LOG_FORMAT"] == "${LOG_FORMAT:-json}"


@pytest.mark.parametrize("service", ["admin", "mpi", "integration-hub"])
def test_the_retention_of_the_audit_logs_reaches_the_services_that_have_one(service):
    """T-21. Without a value, everything is kept: an upgrade must not delete a legal record."""
    assert _base_service(service)["environment"]["AUDIT_RETENTION_DAYS"] == "${AUDIT_RETENTION_DAYS:-0}"


@pytest.mark.parametrize("path", [
    "base.yml", *(f"profiles/{p.name}" for p in sorted((REPO_ROOT / "compose/profiles").glob("*.yml")))])
def test_the_logs_of_every_container_have_a_limit(path):
    """ST-02. Docker keeps every line for ever by default, until the disk is full."""
    services = yaml.safe_load((REPO_ROOT / "compose" / path).read_text())["services"]
    limits = {name: (service.get("logging") or {}).get("options", {}) for name, service in services.items()}
    assert limits
    assert [name for name, options in limits.items() if not {"max-size", "max-file"} <= options.keys()] == []


def test_only_the_ai_controller_can_ask_docker_for_a_container():
    """DEF-125: whoever can, gets the disk of the server."""
    imaging = yaml.safe_load((REPO_ROOT / "compose/profiles/imaging.yml").read_text())
    assert imaging["networks"]["docker-api"] == {"internal": True}
    assert imaging["services"]["docker-socket-proxy"]["networks"] == ["docker-api"]
    neighbours = {
        (name, network)
        for file in (REPO_ROOT / "compose").rglob("*.yml")
        for name, service in (yaml.safe_load(file.read_text()).get("services") or {}).items()
        for network in service.get("networks", []) if network != "openhis-net"}
    assert neighbours == {("docker-socket-proxy", "docker-api"), ("ai-controller", "docker-api")}


def test_an_ai_image_has_no_network():
    """DEF-126: in the one of the services, it read and changed every image and every result."""
    ai = _profile_service("imaging", "ai-controller")
    assert ai["environment"]["POC_NETWORK"] == "${POC_NETWORK:-none}"
    assert "POC_NETWORK=none" in (REPO_ROOT / ".env.example").read_text().splitlines()
