#!/usr/bin/env python3
"""
OPM — OpenHIS Platform Manager

Profile-driven deployment CLI for the OpenHIS platform.

Quick start:
    python platform/opm.py init
    python platform/opm.py enable emr laboratory
    python platform/opm.py status

All docker compose operations run from the project root.
OPM wraps the Makefile logic — it does not replace it.
"""
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Optional

import click
import yaml

#: Single source of truth for the package version — pyproject.toml reads it
#: via [tool.hatch.version] path = "opm.py".
__version__ = "0.8.2-beta.1"

# ── Path resolution ────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).parent.parent
COMPOSE_DIR = REPO_ROOT / "compose"
ENV_FILE = REPO_ROOT / ".env"
SSL_DIR = REPO_ROOT / "infra" / "ssl"

sys.path.insert(0, str(Path(__file__).parent))
from profile_engine import (
    AVAILABLE_PROFILES,
    check_dependencies,
    estimate_ram_mb,
    resolve_compose_files,
)
from nginx_gen import render as nginx_render, reload_nginx
from infra_render import (
    DEV_DEFAULTS,
    PUBLIC_URL_KEY,
    InfraRenderError,
    keep_private,
    public_url,
    render_templates,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _read_env(path: Optional[Path] = None) -> dict:
    """Parse a .env-style file (default: the repo's) into a dict."""
    path = path or ENV_FILE
    env: dict = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
    return env


def _write_env(env: dict, path: Optional[Path] = None) -> None:
    """
    Write *env* to *path* (default: the repo's .env), preserving comments and blank lines.

    The existing file (or .env.example on first run) is used as the layout:
    assignment lines whose key appears in *env* get the new value in place;
    every other line — comments, blanks, untouched assignments — is kept
    verbatim.  Keys not present in the layout are appended at the end.
    """
    path = path or ENV_FILE
    layout = path if path.exists() else REPO_ROOT / ".env.example"
    base_lines = layout.read_text().splitlines() if layout.exists() else []

    remaining = dict(env)
    out: list[str] = []
    for line in base_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)

    if remaining:
        if out:
            out.append("")
        out.append("# ── Added by opm init ────────────────────────────────────────────────────────")
        out.extend(f"{k}={v}" for k, v in remaining.items())

    path.touch(mode=0o600)
    keep_private(path)
    path.write_text("\n".join(out) + "\n")


def _active_profiles() -> list[str]:
    env = _read_env()
    raw = env.get("OPENHIS_PROFILES", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _set_profiles(profiles: list[str]) -> None:
    env = _read_env()
    env["OPENHIS_PROFILES"] = ",".join(profiles)
    _write_env(env)


def _compose_cmd(profiles: list[str]) -> list[str]:
    """Build the docker compose command prefix for given profiles."""
    files = resolve_compose_files(profiles)
    cmd = ["docker", "compose"]
    for f in files:
        cmd += ["-f", f]
    return cmd


def _run(cmd: list[str]) -> int:
    """Show and run a command that may be long, such as a download: the operator decides when to stop it."""
    click.echo(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=str(REPO_ROOT), timeout=None).returncode


def _ask(cmd: list[str], timeout: int = 60) -> int:
    """Run a command that answers at once; exits 2 if it does not."""
    try:
        return subprocess.run(cmd, cwd=str(REPO_ROOT), timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        click.echo(f"  ERROR: Docker did not answer within {timeout} s.", err=True)
        sys.exit(2)


def _checked_public_url(value: Optional[str]) -> str:
    """The public address, normalised; exits with the reason if it cannot work."""
    try:
        return public_url(value)
    except InfraRenderError as exc:
        click.echo(f"\n  ERROR: {exc}", err=True)
        sys.exit(1)


def _address_settings(url: str, env: dict) -> dict:
    """The .env values that go with a public address."""
    https_port = env.get("OPENHIS_HTTPS_PORT") or "443"
    return {
        PUBLIC_URL_KEY: url,
        "OPENHIS_HTTPS_PORT": https_port if url.startswith("https://") else "",
    }


def _prepare_certificate(url: str, ssl_dir: Path) -> None:
    """Give an https:// address a certificate; never replaces an existing one."""
    if not url.startswith("https://"):
        return
    host = url.removeprefix("https://")
    script = REPO_ROOT / "scripts" / "gen_dev_certs.sh"
    crt = ssl_dir / "tls.crt"
    try:
        if crt.exists() or (ssl_dir / "tls.key").exists():
            is_ip = host.replace(".", "").isdigit()
            check = subprocess.run(
                ["openssl", "x509", "-noout", "-checkip" if is_ip else "-checkhost", host, "-in", str(crt)],
                capture_output=True, text=True, timeout=30)
            if "does match" not in check.stdout:
                click.echo(f"  WARNING: {crt} is not a certificate for {host}: browsers will "
                           f"complain.\n  Replace it, or run: bash scripts/gen_dev_certs.sh {host}")
            return
        subprocess.run(["bash", str(script), host], check=True, capture_output=True, text=True,
                       timeout=60, env={**os.environ, "SSL_DIR": str(ssl_dir)})
    except (OSError, subprocess.SubprocessError) as exc:
        click.echo(f"\n  ERROR: no certificate for {host}: {getattr(exc, 'stderr', '') or exc}\n"
                   f"  Put yours in {ssl_dir} (tls.crt and tls.key), then run this command again.",
                   err=True)
        sys.exit(1)
    click.echo(f"  Generated a self-signed certificate in {ssl_dir}. Browsers will warn about it:\n"
               "  replace tls.crt and tls.key with the site's own certificate when you have one.")


# ── CLI ───────────────────────────────────────────────────────────────────────

@click.group()
@click.version_option(__version__, prog_name="opm")
def cli():
    """OpenHIS Platform Manager — manage profiles and deployments."""


# ── opm init ─────────────────────────────────────────────────────────────────

_CHANGEME_SENTINEL = "CHANGE_ME_BEFORE_DEPLOY"

#: Every secret `opm init` must populate.  docker-compose falls back to weak,
#: publicly known dev defaults when any of these is unset — init must leave
#: none of them missing (F#45, F#46).
#:
#: OPENMRS_PASSWORD / OPENELIS_PASSWORD seed the real OpenMRS / OpenELIS
#: admin accounts (compose fallbacks `Admin123` / `adminADMIN!` are public
#: knowledge, and the OpenELIS UI is host-published on :8082).
#: REDIS_PASSWORD: empty = dev no-auth mode; init generates a value, which
#: enables Redis AUTH on initialized stacks (all compose REDIS_URLs and the
#: redis healthcheck already embed/handle it).
_REQUIRED_SECRETS = [
    "POSTGRES_PASSWORD", "MPI_DB_PASS",
    "ADMIN_PASS",
    "REDIS_PASSWORD",
    "KEYCLOAK_ADMIN_PASSWORD", "KEYCLOAK_CLIENT_SECRET", "KEYCLOAK_DB_PASSWORD",
    "INTEGRATION_HUB_KC_CLIENT_SECRET", "HL7_KC_CLIENT_SECRET",
    "ANALYTICS_KC_CLIENT_SECRET", "RIS_KC_CLIENT_SECRET",
    "ORTHANC_KC_CLIENT_SECRET", "AI_CONTROLLER_KC_CLIENT_SECRET",
    "PATIENT_PORTAL_KC_CLIENT_SECRET", "OPENMRS_KC_CLIENT_SECRET",
    "OPENMRS_PASSWORD", "OPENELIS_PASSWORD",
    "ODOO_MASTER_PASS", "ODOO_ADMIN_PASS", "ODOO_OIDC_SECRET",
    "OPENELIS_OIDC_SECRET",
]

#: Legacy per-secret CLI flags / env vars kept for backward compatibility.
_LEGACY_FLAG_KEYS = {
    "POSTGRES_PASSWORD": "--postgres-pass / OPENHIS_POSTGRES_PASS",
    "ADMIN_PASS": "--admin-pass / OPENHIS_ADMIN_PASS",
    "KEYCLOAK_ADMIN_PASSWORD": "--keycloak-pass / OPENHIS_KEYCLOAK_PASS",
    "KEYCLOAK_CLIENT_SECRET": "--keycloak-secret / OPENHIS_KEYCLOAK_SECRET",
}


def _check_secret_strength(value: str) -> bool:
    """True when *value* has ≥16 chars and ≥3 character classes."""
    if len(value) < 16:
        return False
    classes = sum((
        any(c.islower() for c in value),
        any(c.isupper() for c in value),
        any(c.isdigit() for c in value),
        any(not c.isalnum() for c in value),
    ))
    return classes >= 3


def _generate_secret() -> str:
    """Strong random secret (~43 chars urlsafe); retries until it passes the strength check."""
    while True:
        candidate = secrets.token_urlsafe(32)
        if _check_secret_strength(candidate):
            return candidate


def _validate_env_file(path: Path) -> list[str]:
    """
    Re-read *path* from disk and return a list of problems.

    Required secrets must be present, non-empty, not the CHANGEME sentinel
    and pass the strength check; no other variable may hold the sentinel.
    """
    env = _read_env(path)
    problems: list[str] = []
    for key in _REQUIRED_SECRETS:
        value = env.get(key, "")
        if not value:
            problems.append(f"{key} is missing or empty")
        elif value == _CHANGEME_SENTINEL:
            problems.append(f"{key} is still {_CHANGEME_SENTINEL}")
        elif not _check_secret_strength(value):
            problems.append(f"{key} is too weak (need ≥16 chars and ≥3 character classes)")
    for key, value in env.items():
        if key not in _REQUIRED_SECRETS and value == _CHANGEME_SENTINEL:
            problems.append(f"{key} is still {_CHANGEME_SENTINEL}")
    return problems


def _refuse_sentinels(env: dict) -> None:
    """Exit if a value of .env.example was left as is: it is public."""
    unchanged = [key for key, value in env.items() if value == _CHANGEME_SENTINEL]
    if unchanged:
        click.echo(f"  ERROR: still {_CHANGEME_SENTINEL} in .env: {', '.join(unchanged)}.\n"
                   "  Give each one a value of its own.", err=True)
        sys.exit(1)


@cli.command()
@click.option("--non-interactive", is_flag=True,
              help="No prompts: secrets come from flags/env vars or --auto-generate; "
                   "fails if any secret would be left unset.")
@click.option("--auto-generate/--prompt", "auto_generate", default=True,
              help="Auto-generate strong random values for missing secrets (default), "
                   "or prompt for each one.")
@click.option("--postgres-pass", envvar="OPENHIS_POSTGRES_PASS", default=None,
              help="PostgreSQL password (optional; overrides auto-generation).")
@click.option("--admin-pass", envvar="OPENHIS_ADMIN_PASS", default=None,
              help="Admin panel password (optional; overrides auto-generation).")
@click.option("--keycloak-pass", envvar="OPENHIS_KEYCLOAK_PASS", default=None,
              help="Keycloak admin password (optional; overrides auto-generation).")
@click.option("--keycloak-secret", envvar="OPENHIS_KEYCLOAK_SECRET", default=None,
              help="Keycloak client secret (optional; overrides auto-generation).")
@click.option("--public-url", "address", envvar=PUBLIC_URL_KEY, default=None,
              help="Address users type in their browser: https://<name or IP address>, or "
                   "http://localhost (default) to use this computer only.")
@click.option("--validate/--no-validate", "validate", default=True,
              help="After writing, re-read .env from disk and fail on empty, "
                   "sentinel or weak secret values (default: on).")
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="Write .env and rendered infra files under this directory instead "
                   "of the repo root (dry-run / testing; skips nginx render).")
def init(non_interactive: bool, auto_generate: bool, postgres_pass, admin_pass,
         keycloak_pass, keycloak_secret, address: Optional[str], validate: bool,
         output_dir: Optional[Path]):
    """First-run wizard: choose profiles, set ALL secrets, write .env, render infra."""
    click.echo("\n  OpenHIS Platform Manager — first-run setup\n")

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
    env_path = (output_dir / ".env") if output_dir else ENV_FILE

    if env_path.exists() and not non_interactive:
        if not click.confirm(f"  .env already exists at {env_path}. Overwrite?"):
            click.echo("  Aborted.")
            return

    env: dict = {}

    # Public address — keeps the one already in .env unless told otherwise
    previous = _read_env(env_path)
    if address is None:
        address = previous.get(PUBLIC_URL_KEY) or "http://localhost"
        if not non_interactive:
            click.echo("  Address users will type in their browser: https:// and the name or IP\n"
                       "  address of this server, or http://localhost to use this computer only.")
            address = click.prompt("  Address", default=address)
            click.echo()
    address = _checked_public_url(address)
    env.update(_address_settings(address, previous))

    # Profile selection
    click.echo("  Available profiles:")
    for i, p in enumerate(AVAILABLE_PROFILES, 1):
        click.echo(f"    {i}. {p}")

    if non_interactive:
        chosen = ["emr", "laboratory", "erp", "imaging", "analytics"]
    else:
        raw = click.prompt(
            "\n  Profiles to enable (comma-separated, or 'all')",
            default="emr,laboratory,imaging,analytics",
        )
        if raw.strip().lower() == "all":
            chosen = list(AVAILABLE_PROFILES)
        else:
            chosen = [p.strip() for p in raw.split(",") if p.strip() in AVAILABLE_PROFILES]

    env["OPENHIS_PROFILES"] = ",".join(chosen)

    # RAM estimate
    ram = estimate_ram_mb(chosen)
    click.echo(f"\n  Estimated RAM requirement: {ram} MB ({ram // 1024} GB)")

    # ── Secrets ──
    # Resolution order per key: legacy flag → env var of the same name →
    # auto-generate (default) → interactive prompt.  In --non-interactive
    # mode without --auto-generate, every key must be supplied explicitly —
    # nothing may silently fall through to a compose `${VAR:-default}`.
    flag_values = {
        "POSTGRES_PASSWORD": postgres_pass,
        "ADMIN_PASS": admin_pass,
        "KEYCLOAK_ADMIN_PASSWORD": keycloak_pass,
        "KEYCLOAK_CLIENT_SECRET": keycloak_secret,
    }
    supplied: list[str] = []
    generated: list[str] = []
    prompted: list[str] = []
    missing: list[str] = []

    if not non_interactive and not auto_generate:
        click.echo()

    for key in _REQUIRED_SECRETS:
        value = flag_values.get(key) or os.environ.get(key)
        if value:
            supplied.append(key)
        elif auto_generate:
            value = _generate_secret()
            generated.append(key)
        elif non_interactive:
            missing.append(_LEGACY_FLAG_KEYS.get(key, f"{key} env var"))
            continue
        else:
            value = click.prompt(f"  {key}", hide_input=True)
            prompted.append(key)
        env[key] = value

    if missing:
        click.echo(
            "\n  ERROR: --non-interactive without --auto-generate requires every "
            "secret to be supplied explicitly.\n  Missing:\n"
            + "".join(f"    • {m}\n" for m in missing),
            err=True,
        )
        sys.exit(1)

    click.echo(
        f"\n  Secrets: {len(generated)} auto-generated, "
        f"{len(prompted)} prompted, {len(supplied)} supplied"
    )
    if generated:
        click.echo("  Auto-generated (values never shown): " + ", ".join(generated))

    env["POSTGRES_USER"] = "openhis"
    env["ADMIN_USER"] = "admin"
    env["KEYCLOAK_ADMIN"] = "admin"

    _write_env(env, env_path)
    click.echo(f"\n  Wrote {env_path}")

    # Validate the file actually written to disk — not the in-memory dict.
    if validate:
        problems = _validate_env_file(env_path)
        if problems:
            click.echo(
                f"\n  ERROR: {env_path} failed validation:\n"
                + "".join(f"    • {p}\n" for p in problems)
                + "  Fix the values above, or re-run with --no-validate to skip.",
                err=True,
            )
            sys.exit(1)
        click.echo("  Validation passed: no empty, sentinel, or weak secret values.")

    _prepare_certificate(address, (output_dir / "infra" / "ssl") if output_dir else SSL_DIR)

    # Render nginx config (in-place only — meaningless for a dry-run dir)
    if output_dir is not None:
        click.echo("  Skipped nginx render (--output-dir set).")
    else:
        nginx_render(chosen, public_url=address)
        click.echo("  Rendered infra/nginx/nginx.conf")

    # Render secret-bearing infra templates (Keycloak realm + the matching
    # OpenMRS/OpenELIS consumer-side OIDC config) from .env
    try:
        rendered = render_templates(
            _read_env(env_path),
            out_root=(output_dir / "infra") if output_dir else None,
        )
    except InfraRenderError as exc:
        click.echo(f"\n  ERROR: {exc}", err=True)
        sys.exit(1)
    for path in rendered:
        click.echo(f"  Rendered {path}")

    click.echo("\n  Done. Run `opm up` or `make up` to start the stack.")
    click.echo(f"  Then open {address}/\n")


# ── opm set-address ──────────────────────────────────────────────────────────

@cli.command("set-address")
@click.argument("address")
def set_address(address: str):
    """Change the address users type in their browser.

    ADDRESS is https://<name or IP address of this server>, or http://localhost
    to use this computer only. Passwords and secrets are left as they are.
    """
    env = _read_env()
    if not env:
        click.echo(f"  ERROR: {ENV_FILE} not found — run `opm init` first.", err=True)
        sys.exit(1)
    _refuse_sentinels(env)
    url = _checked_public_url(address)
    settings = _address_settings(url, env)

    _prepare_certificate(url, SSL_DIR)
    try:
        render_templates({**env, **settings})
    except InfraRenderError as exc:
        click.echo(f"\n  ERROR: {exc}", err=True)
        sys.exit(1)
    nginx_render(_active_profiles(), public_url=url)
    _write_env(settings)
    click.echo(f"  The public address is now {url}\n"
               "  Run `make up` to apply it. OpenMRS and OpenELIS restart, which takes several minutes.")


# ── opm enable ───────────────────────────────────────────────────────────────

@cli.command()
@click.argument("profiles", nargs=-1, required=True)
@click.option("--no-start", is_flag=True, help="Update config only, do not start containers")
def enable(profiles: tuple, no_start: bool):
    """Enable one or more profiles and start their containers."""
    address = _checked_public_url(_read_env().get(PUBLIC_URL_KEY))
    active = _active_profiles()
    to_add = [p for p in profiles if p not in active]

    for p in to_add:
        if p not in AVAILABLE_PROFILES:
            click.echo(f"  Unknown profile: {p}. Available: {', '.join(AVAILABLE_PROFILES)}")
            sys.exit(1)

    if not to_add:
        click.echo("  All specified profiles are already enabled.")
        return

    new_active = active + to_add

    # Dependency check
    warnings = check_dependencies(new_active)
    for w in warnings:
        click.echo(f"  WARNING: {w}")

    # RAM estimate
    ram = estimate_ram_mb(new_active)
    click.echo(f"  RAM estimate after enable: {ram} MB")

    _set_profiles(new_active)
    click.echo(f"  Updated OPENHIS_PROFILES: {','.join(new_active)}")

    nginx_render(new_active, public_url=address)
    click.echo("  Regenerated nginx config")

    if not no_start:
        cmd = _compose_cmd(new_active)
        services: list[str] = []
        for p in to_add:
            profile_file = COMPOSE_DIR / "profiles" / f"{p}.yml"
            if profile_file.exists():
                with open(profile_file) as f:
                    doc = yaml.safe_load(f) or {}
                services.extend(doc.get("services", {}).keys())

        rc = _run(cmd + ["up", "-d"] + services)
        if rc != 0:
            click.echo(f"  docker compose exited with code {rc}", err=True)
            sys.exit(rc)

        if reload_nginx():
            click.echo("  nginx reloaded")

    click.echo(f"\n  Enabled: {', '.join(to_add)}\n")


# ── opm disable ──────────────────────────────────────────────────────────────

@cli.command()
@click.argument("profiles", nargs=-1, required=True)
@click.option("--remove-volumes", is_flag=True, help="Also remove named volumes (destructive!)")
def disable(profiles: tuple, remove_volumes: bool):
    """Disable one or more profiles and stop their containers."""
    address = _checked_public_url(_read_env().get(PUBLIC_URL_KEY))
    active = _active_profiles()
    to_remove = [p for p in profiles if p in active]

    if not to_remove:
        click.echo("  None of the specified profiles are currently enabled.")
        return

    if remove_volumes:
        click.confirm(
            f"  This will delete volumes for {to_remove}. This cannot be undone. Continue?",
            abort=True,
        )

    new_active = [p for p in active if p not in to_remove]

    # Stop containers for each disabled profile
    all_services: list[str] = []
    for p in to_remove:
        profile_file = COMPOSE_DIR / "profiles" / f"{p}.yml"
        if profile_file.exists():
            with open(profile_file) as f:
                doc = yaml.safe_load(f) or {}
            all_services.extend(doc.get("services", {}).keys())

    if all_services:
        cmd = _compose_cmd(active)
        stop_cmd = cmd + ["stop"] + all_services
        _run(stop_cmd)
        if remove_volumes:
            _run(cmd + ["rm", "-f", "-v"] + all_services)

    _set_profiles(new_active)
    nginx_render(new_active, public_url=address)
    reload_nginx()

    click.echo(f"\n  Disabled: {', '.join(to_remove)}\n")


# ── opm up ────────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--detach/--no-detach", default=True, help="Run in background (default: yes)")
def up(detach: bool):
    """Start all active profiles."""
    active = _active_profiles()
    if not active:
        click.echo("  No profiles enabled. Run `opm init` or `opm enable <profile>`.")
        sys.exit(1)

    cmd = _compose_cmd(active) + ["up"]
    if detach:
        cmd.append("-d")
    rc = _run(cmd)
    sys.exit(rc)


# ── opm down ─────────────────────────────────────────────────────────────────

@cli.command()
def down():
    """Stop and remove all running containers (keeps volumes)."""
    active = _active_profiles()
    if not active:
        click.echo("  No profiles active.")
        return
    rc = _run(_compose_cmd(active) + ["down"])
    sys.exit(rc)


# ── opm status ───────────────────────────────────────────────────────────────

@cli.command()
def status():
    """Show active profiles and the state of their containers."""
    active = _active_profiles()
    ram = estimate_ram_mb(active)

    click.echo(f"\n  Active profiles: {', '.join(active) if active else '(none)'}")
    click.echo(f"  RAM estimate:    {ram} MB\n")

    sys.exit(_ask(_compose_cmd(active) + ["ps", "-a", "--format", "table {{.Service}}\t{{.Status}}"]))


# ── opm upgrade ──────────────────────────────────────────────────────────────

@cli.command()
@click.argument("profiles", nargs=-1)
@click.option("--timeout", default=1800, show_default=True,
              help="Longest wait for one service, in seconds. Its health check may give up before.")
def upgrade(profiles: tuple, timeout: int):
    """
    Pull or build the images of active profiles, and restart services one at a time.

    Waits for each service to pass its healthcheck before moving to the next.
    Stateful apps (OpenMRS, OpenELIS, Odoo) can take several minutes.
    For the services that are always on, use `make up-build`.
    """
    active = _active_profiles()
    unknown = [p for p in profiles if p not in active]
    if unknown:
        click.echo(f"  Not an active profile: {', '.join(unknown)}. Active: {', '.join(active)}.\n"
                   "  For the services that are always on, use `make up-build`.", err=True)
        sys.exit(1)

    failed: list[str] = []
    for p in profiles or active:
        with open(COMPOSE_DIR / "profiles" / f"{p}.yml") as f:
            services = (yaml.safe_load(f) or {}).get("services", {})

        click.echo(f"\n  Upgrading profile '{p}' ({len(services)} services)...")
        cmd = _compose_cmd(active)

        for svc, settings in services.items():
            click.echo(f"    Pulling {svc}...")
            _run(cmd + ["pull", svc])
            click.echo(f"    Restarting {svc}...")
            start = ["up", "-d", "--no-deps", "--build"]
            if settings.get("restart") != "no":  # a task that ends is never "healthy"
                start += ["--wait", "--wait-timeout", str(timeout)]
            if _run(cmd + start + [svc]) != 0:
                click.echo(f"    ERROR: {svc} did not start, or is not healthy", err=True)
                failed.append(svc)
                if not click.confirm("    Continue with remaining services?"):
                    sys.exit(1)

    if failed:
        click.echo(f"\n  Upgrade done, except: {', '.join(failed)}\n", err=True)
        sys.exit(1)
    click.echo("\n  Upgrade complete.\n")


# ── opm nginx ─────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--reload/--no-reload", default=True, help="Reload nginx after rendering")
@click.option("--dry-run", is_flag=True, help="Print to stdout, do not write file")
def nginx(reload: bool, dry_run: bool):
    """Regenerate nginx.conf from active profiles."""
    address = _checked_public_url(_read_env().get(PUBLIC_URL_KEY))
    active = _active_profiles()
    if dry_run:
        from nginx_gen import build_context, TEMPLATE_PATH
        from jinja2 import Environment, FileSystemLoader
        env = Environment(
            loader=FileSystemLoader(str(TEMPLATE_PATH.parent)),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        template = env.get_template(TEMPLATE_PATH.name)
        click.echo(template.render(**build_context(active, address)))
        return

    nginx_render(active, public_url=address)
    click.echo(f"  Wrote infra/nginx/nginx.conf (profiles: {', '.join(active)})")

    if reload:
        ok = reload_nginx()
        click.echo(f"  nginx reload: {'ok' if ok else 'FAILED'}")


# ── opm render-infra ─────────────────────────────────────────────────────────

@cli.command("render-infra")
@click.option("--validate", is_flag=True,
              help="Check that every template variable is set; write nothing.")
@click.option("--env-file", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Read variables from this file instead of the repo .env.")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="Write rendered files under this directory instead of infra/ (testing).")
def render_infra(validate: bool, env_file: Optional[Path], out_dir: Optional[Path]):
    """Render infra/**/*.j2 secret templates (except nginx) from .env values.

    Refused while a value of .env is still CHANGE_ME_BEFORE_DEPLOY.
    """
    source = env_file if env_file is not None else ENV_FILE
    if not source.exists():
        click.echo(f"  ERROR: {source} not found — run `opm init` first.", err=True)
        sys.exit(1)
    env = _read_env(source)
    _refuse_sentinels(env)
    if env_file is None and not validate:
        keep_private(ENV_FILE)  # it may be a plain copy of .env.example

    try:
        outputs = render_templates(
            env, out_root=out_dir, write=not validate
        )
    except InfraRenderError as exc:
        click.echo(f"  ERROR: {exc}", err=True)
        sys.exit(1)

    if validate:
        click.echo(f"  OK — {len(outputs)} template(s) renderable with values from {source}")
    else:
        for path in outputs:
            click.echo(f"  Rendered {path}")


# ── opm demo-render ──────────────────────────────────────────────────────────

@cli.command("demo-render")
@click.option("--out-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="Write rendered files under this directory instead of infra/ (testing).")
def demo_render(out_dir: Optional[Path]):
    """Render infra templates with well-known DEV-ONLY values (local demo only)."""
    click.echo(
        "  WARNING: rendering with publicly known dev-only secrets — "
        "local demo use only, NEVER in any real deployment."
    )
    if out_dir is None:
        # The services read their secrets from .env: a realm rendered with
        # other values would reject every service-account login.
        env = _read_env(ENV_FILE)
        conflicts = sorted(k for k, v in DEV_DEFAULTS.items() if env.get(k, v) != v)
        if conflicts:
            click.echo(
                f"  ERROR: {ENV_FILE} sets other values for: {', '.join(conflicts)}.\n"
                "  Run `opm render-infra` to render from .env instead.",
                err=True,
            )
            sys.exit(1)
        if env.get("KEYCLOAK_ADMIN_PASSWORD", "") in ("", _CHANGEME_SENTINEL):
            # Compose has no default for it. Not from the layout of .env.example:
            # its other values would contradict the demo realm.
            ENV_FILE.touch(mode=0o600)
            _write_env({"KEYCLOAK_ADMIN_PASSWORD": _generate_secret()})
            click.echo(f"  Wrote KEYCLOAK_ADMIN_PASSWORD (Keycloak console, user admin) in {ENV_FILE}")
    try:
        outputs = render_templates(
            {**DEV_DEFAULTS, PUBLIC_URL_KEY: _read_env().get(PUBLIC_URL_KEY, "")},
            out_root=out_dir)
    except InfraRenderError as exc:
        click.echo(f"  ERROR: {exc}", err=True)
        sys.exit(1)
    for path in outputs:
        click.echo(f"  Rendered {path}")


# ── opm add-service ──────────────────────────────────────────────────────────

_SERVICE_MAIN = '''\
"""@NAME@ — OpenHIS native service."""
import logging
import os
import sys
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from openhis_sdk.auth import JWTMiddleware, require_roles
from openhis_sdk.logging import configure
from openhis_sdk.metrics import MetricsMiddleware, metrics_router

configure("@NAME@")
log = logging.getLogger("@NAME@")

VERSION = "0.1.0"
_REQUIRED_ENV = ["KEYCLOAK_URL"]


def _check_env() -> None:
    missing = [k for k in _REQUIRED_ENV if not os.getenv(k)]
    if missing:
        sys.exit(f"FATAL: Missing required env vars: {', '.join(missing)}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _check_env()
    log.info("ready")
    yield


app = FastAPI(title="@NAME@", version=VERSION,
              root_path=os.environ.get("ROOT_PATH", ""), lifespan=lifespan)
app.add_middleware(JWTMiddleware)
app.add_middleware(MetricsMiddleware, service="@NAME@")
app.include_router(metrics_router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "@NAME@", "version": VERSION}


# A valid token is not enough: patients have one too. Give every route its roles.
@app.get("/api/example", dependencies=[Depends(require_roles("admin"))])
def example():
    return {"hello": "@NAME@"}
'''

_SERVICE_DOCKERFILE = '''\
# Build context: the root of the repository, for the shared SDK.
FROM python:3.11-slim

RUN apt-get update \\
 && apt-get install -y --no-install-recommends curl \\
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY libs/openhis_sdk /openhis_sdk
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -e /openhis_sdk

COPY services/@NAME@/requirements.txt .
RUN pip install --no-cache-dir -c /openhis_sdk/constraints.txt -r requirements.txt

COPY services/@NAME@/ .

ENTRYPOINT ["/openhis_sdk/without-root.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "@PORT@"]
'''

_SERVICE_COMPOSE = '''\
  @NAME@:
    build:
      context: ..
      dockerfile: services/@NAME@/Dockerfile
    environment:
      <<: *logs
      ROOT_PATH: @PATH@
      KEYCLOAK_URL: http://keycloak:8080/keycloak
      KEYCLOAK_AUDIENCE: openhis-platform
    networks: [openhis-net]
    restart: unless-stopped
    logging: *logging
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:@PORT@/api/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
'''


@cli.command("add-service")
@click.argument("name")
@click.option("--port", default=8020, help="Service HTTP port inside the container")
@click.option("--profile", default="base", help="Profile this service belongs to")
@click.option("--nginx-path", default=None, help="nginx location prefix (e.g. /my-service)")
def add_service(name: str, port: int, profile: str, nginx_path: Optional[str]):
    """Scaffold a new native FastAPI service from the standard template."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise click.BadParameter("lowercase letters, digits and hyphens only", param_hint="NAME")
    svc_dir = REPO_ROOT / "services" / name
    if svc_dir.exists():
        click.echo(f"  Directory {svc_dir} already exists. Aborting.")
        sys.exit(1)
    path = "/" + (nginx_path or name).strip("/")

    def fill(template: str) -> str:
        return template.replace("@NAME@", name).replace("@PORT@", str(port)).replace("@PATH@", path)

    manifest = {
        "name": name,
        "display_name": name.replace("-", " ").title(),
        "port": port,
        "profile": profile,
        "nginx_path": f"{path}/",
        "health_path": "/api/health",
        "bus": {"publishes": [], "subscribes": []},
        "env": {"required": ["KEYCLOAK_URL"], "optional": ["ROOT_PATH"]},
        "depends_on": [],
        "description": "What this service does.",
    }
    svc_dir.mkdir(parents=True)
    (svc_dir / "main.py").write_text(fill(_SERVICE_MAIN))
    (svc_dir / "Dockerfile").write_text(fill(_SERVICE_DOCKERFILE))
    # Names only: the versions are in libs/openhis_sdk/constraints.txt.
    (svc_dir / "requirements.txt").write_text("fastapi\nuvicorn[standard]\n")
    (svc_dir / "openhis.service.json").write_text(json.dumps(manifest, indent=2) + "\n")

    file = "compose/base.yml" if profile == "base" else f"compose/profiles/{profile}.yml"
    route = (f"Add its address {path}/ to infra/nginx/nginx.conf.j2, like the one of mpi." if profile == "base"
             else f'Add to x-openhis / nginx_routes of this file:\n         - {{ path: {path}/, upstream: "{name}:{port}" }}')
    click.echo(f"""  Created {svc_dir}/

  Next steps:
    1. Add to the services of {file}:

{fill(_SERVICE_COMPOSE)}
    2. {route}
    3. Write its tests in tests/unit/{name}/, and add it to SERVICES in tests/auth/harness.py.
    4. Run: python platform/opm.py nginx && make up-build""")


if __name__ == "__main__":
    cli()
