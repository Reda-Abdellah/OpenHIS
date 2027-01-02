# Security Hardening Guide

This document covers the steps required before running OpenHIS in a
clinical environment with real patient data.

## Pre-Production Checklist

### Credentials

- [ ] Replace ALL `CHANGE_ME_BEFORE_DEPLOY` values in `.env` (`opm init` does it)
- [ ] Use strong, unique passwords for Postgres, Keycloak admin, and the
      OpenHIS admin user (min 20 chars, mixed case + digits + symbols)
- [ ] Verify `.gitignore` contains `.env` and `.env.*`

### Keycloak

- [ ] Back up the shared PostgreSQL (`make backup`): Keycloak keeps the accounts there
- [ ] Leave "Require SSL" on "External requests" in the realm settings. With "All requests",
      no service can sign in any more: they reach Keycloak over HTTP inside the Docker network
- [ ] The console is at `/keycloak/admin/` on the address of the platform: whoever reaches the
      platform can try a password there. Use a strong one, with a second factor

### MLLP / HL7

- [ ] Do not send HL7 messages across a network that you do not control: the port 2575 has no
      encryption and no password, and no setting adds them. Use a VPN or a TLS proxy (stunnel)
- [ ] Configure `MLLP_MAX_MSG_BYTES` (default: 1048576 — 1 MB)
- [ ] If you set `OPENHIS_MLLP_PORT`, let only the known HL7 senders reach this port,
      with a firewall outside this server (ufw does not filter the ports of Docker)
- [ ] If you set `ORU_MLLP_HOST`, the laboratory results leave without encryption: keep
      the receiver inside the network of the hospital, or use a VPN or a TLS proxy

### Redis

- [ ] Ensure `infra/redis/redis.conf` has `appendonly yes`
- [ ] Set `REDIS_PASSWORD` in `.env`: the server and every service use it
- [ ] Do not expose Redis port 6379 outside the Docker network

### TLS / Network

- [ ] Give the platform an `https://` address (`opm set-address`) and replace the
      self-signed certificate of `infra/ssl/` with a valid one
- [ ] Leave ports 8082 (OpenELIS) and 8069 (Odoo) closed to other computers, as they
      are: they serve plain HTTP, and everything is available through nginx
- [ ] Restrict the Docker network to the hospital intranet / VPN
- [ ] Give an account on the server to its administrators only: from there, Orthanc
      answers without a password (nginx protects it from everyone else)
- [ ] Enable Postgres `ssl = on` and provide `sslcert`/`sslkey`

### Audit

There is no common audit log. Each of these keeps its own, for ever unless you set
`AUDIT_RETENTION_DAYS` (see [data-retention.md](data-retention.md)):

- [ ] the exchanges between systems: `/integration-hub/api/audit`
- [ ] the changes to the patients of the MPI: *Audit* in the page of the MPI
- [ ] the administration, users included: *Audit* in the admin page
- [ ] the sign-ins, the refused ones too, and the changes to the accounts: *Events* in the Keycloak console. On a site
      installed before version 0.8.3, turn it on first ([how](../upgrading-to-0.8.md#the-log-of-the-sign-ins))
- [ ] the clinical applications: OpenMRS, OpenELIS and Odoo have their own logs

The technical logs (`make logs`) leave out what was searched, but an error can still name a patient: read a log before you
send it to somebody.

### Imaging

- [ ] Set `ENV=production` in `.env`: the DICOM simulator, with which administrators and
      radiologists can write invented images in Orthanc, then refuses to start

## What the platform already enforces (2026-06 hardening wave)

The following protections now ship enabled in the tree — the checklist
above covers what *you* still have to do per deployment:

- **MLLP is closed to other computers by default** — open it deliberately with
  `OPENHIS_MLLP_PORT` in `.env`, and apply the firewall restriction from the MLLP
  checklist above.
- **Redis AUTH** — set `REDIS_PASSWORD` in `.env` and every service and the
  event bus connect with it (empty keeps the open dev behaviour).
- **nginx njs RS256 gate** — the njs guard verifies RS256 JWT signatures
  against the Keycloak JWKS (not just token structure/expiry); `/orthanc/`
  is role-gated behind it and machine-to-machine FHIR routes are restricted
  to the pinned `openhis-net` subnet.
- **docker-socket-proxy** — ai-controller reaches Docker through a
  socket proxy instead of mounting `/var/run/docker.sock`. The proxy accepts any
  container, even one that mounts the disk of the server: it has a network of its
  own, where nobody else can call it. Never add a service to `docker-api`;
  pipeline containers are restricted to the `POC_ALLOWED_IMAGES` allowlist
  and run with memory/CPU/pids caps plus `no-new-privileges`, and without any network
  (`POC_NETWORK`): inside `openhis-net`, Orthanc and the FHIR store of OpenELIS ask for
  no password. So never connect a program that you do not trust to this network.
- **No root in the services**: each one of `services/` starts as root, gives the files of its volume to the account
  10001, then runs with this account, without any Linux capability: a flaw in a service is harder to use. An existing
  site has nothing to do, and can go back to an older version. The applications of other projects keep the account
  that their image has.
- **`opm init` generates strong secrets** — every required secret is
  auto-generated (weak supplied passwords are rejected) and the Keycloak
  realm is rendered from `infra/keycloak/openhis-realm.json.j2` with those
  values. The rendered realm is gitignored: fresh clones must run
  `opm init` (or `opm demo-render` for throwaway dev values) before the
  first `make up`.
- **The passwords are closed to the other accounts of the server** — `opm`
  gives `.env` to its owner only, and closes the folders of the files it
  renders with secrets. To share them with a group of administrators, use
  `chmod 640 .env` and `chmod 750` on the folders: `opm` keeps these rights.
- **Keycloak runs in production mode** — on every installation. nginx serves the
  HTTPS; Keycloak is reachable over HTTP inside the Docker network only.
- **No default password for the Keycloak console** — Compose refuses to start
  without `KEYCLOAK_ADMIN_PASSWORD`, and `opm render-infra` refuses an `.env`
  that still holds `CHANGE_ME_BEFORE_DEPLOY`.
- **`/metrics` exposure model** — every native service serves a JWT-exempt
  Prometheus `GET /metrics`, but nginx returns 404 for it externally;
  scraping only works from inside the compose network
  (e.g. `http://mpi:8007/metrics`).
- **`DEV_MODE` guard** — `DEV_MODE=true` (JWT bypass) refuses to boot
  unless `ENV=development`, so the bypass cannot reach staging or
  production containers.

- **Patient-portal sign-in limit** — 5 wrong birth dates block an MRN for
  15 minutes, doubling up to 24 hours. This slows guessing against one patient;
  it does not stop a few guesses on each of many MRNs. MRN + birth date is weak
  authentication: keep the portal on a trusted network.

## Parts that get no correction any more

`scripts/check_support.py` runs each Monday. Two parts are behind, and it does not see them:

- **Odoo 17** (`erp` profile): its publisher stopped the standard support in September 2026, and the image was last built that
  month. Only the staff needs it: keep `/odoo/` and `/web` away from the other networks.
- **The database of OpenELIS** (`laboratory` profile): the image of its publisher has PostgreSQL 14.4. Only the containers of
  the platform can reach it.

## Reporting Vulnerabilities

See [SECURITY.md](../../SECURITY.md) at the repo root and the
[contributor security policy](../guidelines_for_contributors/SECURITY.md).
