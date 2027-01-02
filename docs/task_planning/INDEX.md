# INDEX — OpenHIS task board

> Single source of truth for **status**. Task definitions live in the plan
> files; conventions in [README.md](README.md). Update this file in the same
> PR as the work. Last updated: **2027-01-02** (DEF-128 to DEF-137).

---

## Epics

| ID | Epic | Outcome | Plan | Status |
|---|---|---|---|---|
| EP-01 | **Salvage platform work from study branch** | Every non-CDS improvement of the June-2026 wave merged to `master`; zero BioGML/CDS artefact imported; study branch retired | [PLAN-2026-07](PLAN-2026-07-salvage-and-release.md) Phase S | `DONE 2026-07-09` (9/9) |
| EP-02 | **Live validation — zero open defects** | Full-stack e2e green, all `xfail` markers for fixed defects removed, defect registry at 0 open | [PLAN-2026-07](PLAN-2026-07-salvage-and-release.md) Phase V | `DONE 2026-07-10` — **0 open defects**; remaining e2e xfails are seed gaps, not defects |
| EP-03 | **Public releases** (`v0.6.0-alpha`, `v0.7.0-alpha`, `v0.8.0-beta`, `v0.8.1-beta`, `v0.8.2-beta`, `v0.8.3-beta`) | Tag + GHCR images + `openhis-opm` on PyPI + quickstart demo | [PLAN-2026-07](PLAN-2026-07-salvage-and-release.md) Phase R | `WIP` — images and GitHub releases are out; R-03 and R-04 remain |
| EP-04 | **Audit remediation backlog** | Remaining T-tasks not covered by the salvage (T-12…T-15, T-17…T-35) triaged and executed | [REMEDIATION_PLAN.md](REMEDIATION_PLAN.md) | `DONE` 2027-01-01; the outcome of each task is in the plan |
| EP-05 | **Product backlog (OBJ 1–8)** | Long-term objectives: compliance (OBJ 5), open-source readiness (OBJ 6), observability (OBJ 8)… | [4_TODO_list.md](4_TODO_list.md) | `TODO` — unscheduled reservoir |
| EP-06 | **A stable platform** | Runs for months alone, survives a power cut and a restore, upgrades by the book | [PLAN-2026-12](PLAN-2026-12-stability.md) | `DONE` 2026-12-31 |

---

## Board

### 🔵 To do

| Task | Title | Epic | Prio | Depends on |
|---|---|---|---|---|
| R-03 | Publish `openhis-opm` to PyPI — the job is ready and the GitHub environment exists. Left, on pypi.org: declare the publisher (project `openhis-opm`, workflow `release.yml`, environment `pypi`), then run the job of the last release again | EP-03 | P1 | account on pypi.org |
| R-04 | Record quickstart demo (human: film `opm init` → `make up` → portal tour, docs/quickstart.md as script) | EP-03 | P2 | — |

### 🟡 In progress

| Task | Title | Epic | Branch | Since |
|---|---|---|---|---|
| — | | | | |

### 🔴 Blocked

| Task | Title | Epic | Blocked by |
|---|---|---|---|
| — | | | |

### 🟢 Done

| Task | Title | Epic | Date | PR |
|---|---|---|---|---|
| S-00 | IP hygiene — bundle + quarantine study branch (`~/openhis-cds-study.bundle`, restore verified, no remote ref) | EP-01 | 2026-07-09 | local ops |
| S-01 | SDK — bus DLQ + Prometheus metrics (imports T-07, part of T-04; 364 tests green) | EP-01 | 2026-07-09 | merge `d8d42b4` |
| S-02 | Infra security hardening — imports T-01, T-04, T-06…T-10 (realm/extra.properties templated, njs RS256, socket-proxy, MLLP internal; compose renders all profiles) | EP-01 | 2026-07-09 | merge `97d3ada` |
| S-03 | Service lockdowns + defect fixes — DEF-001/002/007/008/010 fixed in code (pending V-01); T-02/03/05/06/16; MPI matcher + FHIR facade; auth harness; hub `/api/context` surface; 631 tests green | EP-01 | 2026-07-09 | merge `521bc22` |
| S-04 | MPI benchmark suite (precision/recall floors) + ADR-0006 docs + DEF-004 fix (xfail promoted) | EP-01 | 2026-07-09 | merge `665bd41` |
| S-05 | CI wiring — auth harness + benchmarks on PR, MPI Postgres sidecar (DEF-003), e2e job with demo-render step | EP-01 | 2026-07-09 | merge `aaec13a` |
| S-06 | Backup & restore tooling (`make backup`/`restore`, completeness self-test, dry-run exercised) | EP-01 | 2026-07-09 | merge `b09b3ac` |
| S-07 | OPM PyPI packaging (`opm --version` OK) + quickstart + ROADMAP rewritten without CDS + design notes | EP-01 | 2026-07-09 | merge `3bafcc2` |
| S-08 | Root reconciliation (README/CLAUDE.md stripped), repo-wide CDS gate clean, study branch deleted (bundle kept) — 738 tests green, 0 xfail | EP-01 | 2026-07-09 | merge `d1dfef7`+ |
| V-01 | Live e2e validation — **64 passed, 0 failed, 5 xfail** on the full clinical stack; DEF-001/002/007/008 closed live, DEF-010 code-complete (hub consumer shipped); found & fixed: compose audience vars, nginx `$remote_user` crash, `token.py` stdlib shadowing (T-17), redis-py ≥6 timeout, analytics API↔V&V drift; opened DEF-011/DEF-012 | EP-02 | 2026-07-10 | see merge |
| D-02 | OpenELIS backing FHIR store (`oe-fhir-store` HAPI, laboratory profile) — DEF-012 **and** DEF-010 closed live; e2e S1.6 passes hard (65 passed, 0 failed); also fixed empty-body-201 parse + master→oe dedup map in the hub | EP-02 | 2026-07-10 | see merge |
| D-01 | DEF-011 closed — oauth2login's `OAuth2ServiceAccountFilter` accepts bearer JWTs once the matching OpenMRS user exists: new `openmrs-init` one-shot provisions `service-account-integration-hub-sa` (SQL, idempotent); lab-result reads moved to the OE FHIR store; e2e S2.4 & S2.6 pass live end-to-end — **67 passed, 0 failed, 2 seed-gap xfail** | EP-02 | 2026-07-10 | see merge |
| R-01 | `v0.6.0-alpha` cut — CHANGELOG frozen with release summary, annotated tag created locally, opm 0.6.0-alpha.1, release.yml upgraded (section-only notes + PyPI Trusted Publishing job); fires on `git push origin v0.6.0-alpha` | EP-03 | 2026-07-10 | merge `2e1f65a` |
| R-02 | Docker images on GHCR and GitHub release of `v0.6.0-alpha`, by `release.yml` | EP-03 | 2026-07-10 | tag `v0.6.0-alpha` |
| R-05 | `v0.7.0-alpha` cut — CHANGELOG frozen, [upgrade guide](../upgrading-to-0.7.md) replayed on a 0.6 site (`base` profile), opm 0.7.0-alpha.1 | EP-03 | 2026-12-27 | `release/0.7.0-alpha` |
| T-19 | `opm status`, `config` and `upgrade` do what they say; time limits on the calls to Docker | EP-04 | 2026-12-27 | `fix/T-19-opm-commands` |
| T-21 | `AUDIT_RETENTION_DAYS`: how long the three audit logs are kept (default: for ever) | EP-04 | 2026-12-27 | `feat/T-21-retention` |
| ST-01 | DEF-091: settings and switches of the dashboard without effect | EP-06 | 2026-12-31 | `fix/dashboard-settings` |
| ST-02 | The logs of each container are limited to 50 MB | EP-06 | 2026-12-31 | `fix/container-logs` |
| ST-03 | Keycloak keeps the accounts in PostgreSQL; existing sites are moved at the first start | EP-06 | 2026-12-31 | `feat/keycloak-postgres` |
| ST-04 | Power cut with work in progress: nothing accepted is lost (DEF-092 to DEF-095) | EP-06 | 2026-12-31 | `fix/power-cut` |
| ST-06 | Fixed versions of the Python libraries, without known vulnerability; python-jose replaced; weekly check | EP-06 | 2026-12-31 | `fix/python-versions` |
| ST-11 | Keycloak 26 instead of 24, which gets no security fix any more | EP-06 | 2026-12-31 | `feat/keycloak-26` |
| ST-05 | Full backup, empty machine, restore, every profile (DEF-097, DEF-098) | EP-06 | 2026-12-31 | `fix/restore-empty-machine` |
| ST-07 | Every task of the remediation plan is done, or closed with the reason | EP-06 | 2026-12-31 | `fix/remediation-leftovers` |
| ST-08 | Upgrade from `v0.7.0-alpha` with data in every profile, and the way back ([guide](../upgrading-to-0.8.md)) | EP-06 | 2026-12-31 | `fix/long-run` |
| ST-09 | Run of four hours, every profile (DEF-099 to DEF-102): memory stable, no restart | EP-06 | 2026-12-31 | `fix/long-run` |
| ST-12 | nginx 1.30 and MySQL 8.4 instead of versions without corrections; weekly check | EP-06 | 2027-01-02 | `chore/supported-versions` |
| ST-10 | `v0.8.0-beta`: CHANGELOG, [upgrade guide](../upgrading-to-0.8.md), opm 0.8.0-beta.1; tag, images and GitHub release | EP-06 | 2026-12-31 | `release/0.8.0-beta` |
| R-06 | `v0.8.1-beta` cut: DEF-116 to DEF-125, upgrade [from 0.8.0](../upgrading-to-0.8.md#from-080-beta) tried with data in every profile, opm 0.8.1-beta.1 | EP-03 | 2027-01-01 | `release/0.8.1-beta` |
| R-07 | `v0.8.2-beta` cut: T-24, DEF-126, DEF-127, upgrade [from 0.8.1](../upgrading-to-0.8.md#from-081-beta) and from 0.7 tried with data in every profile, opm 0.8.2-beta.1 | EP-03 | 2027-01-02 | `release/0.8.2-beta` |
| R-08 | `v0.8.3-beta` cut: DEF-128 to DEF-132, MySQL 8.4, nginx 1.30, upgrade [from 0.8.2](../upgrading-to-0.8.md#from-082-beta) and back tried with data in every profile, opm 0.8.3-beta.1 | EP-03 | 2027-01-02 | `release/0.8.3-beta` |
| T-36 | Odoo 19 instead of 17: conversion of the database of the existing sites (`make upgrade-odoo`), sign-in in a module of ours ([upgrade guide](../upgrading-to-0.9.md)) | EP-06 | 2027-01-02 | `feat/odoo-19` |
| T-24 | The services run without the rights of root; the volumes of the existing sites follow by themselves | EP-04 | 2027-01-01 | `security/containers-without-root` |

---

## Defects (summary — forensics in [test-defect-report-2026-04-14.md](test-defect-report-2026-04-14.md))

| ID | Summary | Status on `master` | Fix arrives via |
|---|---|---|---|
| DEF-001 | Adapter health checks require a Keycloak token | `CLOSED 2026-07-10` — validated live (V-01) | S-03 |
| DEF-002 | Admin registry mutations not audited | `CLOSED 2026-07-10` — validated live (V-01) | S-03 |
| DEF-003 | MPI unit tests require live PostgreSQL | `FIXED IN CI 2026-07-09` — Postgres sidecar + anti-silent-skip guard | S-05 |
| DEF-004 | MPI `find_candidates` self-filters without ids | `FIXED 2026-07-09` — guard `pid is not None`, xfail promoted | S-04 |
| DEF-006 | OpenELIS 302 redirect loop | `RESOLVED 2026-04-19` | — |
| DEF-007 | Analytics refuses every call: "KEYCLOAK_URL missing" | `CLOSED 2026-07-10` — validated live (V-01) | S-03 |
| DEF-008 | HL7 outbound: patient identifiers not persisted | `CLOSED 2026-07-10` — validated live (V-01) | S-03 |
| DEF-010 | Hub has no `patient.synced` consumer → MPI patients not pushed to OpenELIS | `CLOSED 2026-07-10` — validated live, e2e S1.6 asserts the full chain | D-02 |
| DEF-011 | hub↔OpenMRS FHIR sync rejected under oauth2login SSO (302 → login for bearer AND Basic) | `CLOSED 2026-07-10` — SA user provisioned by `openmrs-init`; bearer path validated live | D-01 |
| DEF-012 | OpenELIS FHIR façade 500s on every search/write without a backing FHIR store | `CLOSED 2026-07-10` — `oe-fhir-store` HAPI shipped in the laboratory profile | D-02 |
| DEF-030 | Root `.env` ignored by Compose: stacks run on public default secrets | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-031 | Shared Postgres cannot initialise with the generated `.env` | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-032 | nginx exits when an upstream is absent; `opm enable` never reloads it | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-037 | OpenMRS exits at startup with the current image | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-038 | OpenELIS never starts on a fresh install | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-039 | Services started before Redis never receive events | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-048 | OpenELIS keeps the public admin password, and refuses the hub | `FIXED 2026-12-25 — validated on a local full stack` | fix/ci-green |
| DEF-033 | Same realm administrator password (`admin`) on every site | `FIXED 2026-12-25 — validated on a real Keycloak 24` | fix/keycloak-realm-hardening |
| DEF-034 | `openhis-admin-spa` accepts any redirect address | `FIXED 2026-12-25 — validated on a real Keycloak 24` | fix/keycloak-realm-hardening |
| DEF-035 | User management always refused by Keycloak | `FIXED 2026-12-25 — validated on a real Keycloak 24` | fix/keycloak-realm-hardening |
| DEF-036 | Deactivating one user archives every Odoo user | `FIXED 2026-12-25 — unit tests` | fix/keycloak-realm-hardening |
| DEF-013 | Patient portal: every `/api/me` call is 401 right after a successful login | `FIXED 2026-12-25 — validated on a local full stack` | `fix/portal-session-auth` |
| DEF-014 | Patient portal: unlimited sign-in attempts on MRN + birth date | `FIXED 2026-12-25 — validated on a local full stack` | `fix/portal-session-auth` |
| DEF-015 | Patient portal: an upstream failure is shown as an empty record | `FIXED 2026-12-25 — validated on a local full stack` | `fix/portal-session-auth` |
| DEF-026 | RIS: a report created as FINAL skips `finalized_at`, order completion and hub notification | `FIXED 2026-12-25 — validated on a local full stack` | `fix/ris-report-lifecycle` |
| DEF-027 | RIS: a FINAL report can be silently rewritten | `FIXED 2026-12-25 — validated on a local full stack` | `fix/ris-report-lifecycle` |
| DEF-028 | RIS: report author taken from the request body | `FIXED 2026-12-25 — validated on a local full stack` | `fix/ris-report-lifecycle` |
| DEF-029 | RIS: report notifications to the hub are unauthenticated and lost on error | `FIXED 2026-12-25 — validated on a local full stack` | `fix/ris-report-lifecycle` |
| DEF-016 | Hub: items that could not be delivered are lost, some audited "ok" | `FIXED 2026-12-25 — validated on a local full stack` | `fix/hub-delivery` |
| DEF-017 | Hub: radiology reports are filed empty, under an unknown patient | `FIXED 2026-12-25 — validated on a local full stack` | `fix/hub-delivery` |
| DEF-018 | HL7 inbound: `AA` without storing or handling, ORU values lost | `FIXED 2026-12-25 — validated on a local full stack`. Results are published as `observation.received`, consumed since DEF-044 | `fix/hl7-inbound` |
| DEF-019 | HL7 inbound: Latin-1 names corrupted, messages lost by the MLLP framing | `FIXED 2026-12-25 — validated on a local full stack` | `fix/hl7-inbound` |
| DEF-020 | HL7 HTTP API open without a token (`KEYCLOAK_URL` missing) | `FIXED 2026-12-25 — validated on a local full stack` | `fix/hl7-inbound` |
| DEF-021 | ADT^A40 merges sent to an MPI route that does not exist | `FIXED 2026-12-26 — validated on a local full stack` — an A40 waits for an administrator in the review queue, it never merges by itself | `fix/a40-duplicate-review` |
| DEF-022 | MPI: confirming a duplicate does not merge it; reviewer name taken from the request body | `FIXED 2026-12-25 — validated on a local full stack` | `fix/mpi-merge-search` |
| DEF-023 | MPI: case-sensitive search; exact lookup returns partial matches | `FIXED 2026-12-25 — validated on a local full stack` | `fix/mpi-merge-search` |
| DEF-024 | MPI: names in Arabic script erased before comparison | `FIXED 2026-12-25 — validated on a local full stack` | `fix/mpi-merge-search` |
| DEF-025 | MPI: events for the MRN of a merged record end in the dead-letter queue | `FIXED 2026-12-25 — validated on a local full stack` | `fix/mpi-merge-search` |
| DEF-040 | An incomplete AI result is shown as normal | `FIXED 2026-12-25 — unit tests` | fix/ai-result-undetermined |
| DEF-041 | AI results never reach OpenMRS | `FIXED 2026-12-27 — validated on a local full stack`. Off until the site switches a pipeline on; the demonstrations are refused. Existing sites must add a Keycloak client | `feat/ai-results` |
| DEF-042 | OpenMRS refuses the tokens of the patient portal, the HL7 gateway and the RIS | `FIXED 2026-12-25 — validated on a local full stack` | fix/openmrs-machine-accounts |
| DEF-051 | Imaging orders placed in OpenMRS never reach the RIS (query refused by OpenMRS) | `FIXED 2026-12-25 — validated on a local full stack` | `fix/openmrs-orders` |
| DEF-052 | No laboratory order of OpenMRS reaches OpenELIS (query refused by OpenMRS) | `FIXED 2026-12-25 — validated on a local full stack` — imported by OpenELIS since DEF-060 | `fix/openmrs-orders` |
| DEF-054 | A laboratory result is filed under nobody in OpenMRS, and audited "ok" | `FIXED 2026-12-25 — validated on a local full stack` | `fix/openmrs-orders` |
| DEF-055 | Patients registered in OpenMRS never reach the MPI (empty MRN) | `FIXED 2026-12-25 — validated on a local full stack` — existing sites must delete two Redis keys | `fix/openmrs-orders` |
| DEF-045 | Keycloak loses its users when its container is recreated | `FIXED 2026-12-25 — validated on a real Keycloak 24` | fix/keycloak-persistence-production |
| DEF-046 | Keycloak does not start with the production override | `FIXED 2026-12-25 — validated on a real Keycloak 24` | fix/keycloak-persistence-production |
| DEF-047 | Sign-in only works from a browser on the server itself (`http://localhost` hardcoded) | `FIXED 2026-12-26 — validated on a local full stack` — existing sites must update five Keycloak clients to use another address | `fix/public-address` |
| DEF-044 | HL7 results never reach OpenMRS; radiology reports carry no concept | `FIXED 2026-12-25 — validated on a local full stack`. OpenMRS replaces the laboratory's flag and reference range of numeric results by its own | `fix/hl7-results-to-openmrs` |
| DEF-043 | Patient portal: lab results and imaging can never be shown; OpenMRS patients never reach OpenELIS | `FIXED 2026-12-25 — validated on a local full stack` — existing sites must add the `patient-context` role | `fix/portal-results-imaging` |
| DEF-049 | Analytics shows 0 for every number it cannot read | `FIXED 2026-12-25 — validated on a local full stack` | `fix/analytics-sources` |
| DEF-053 | A restart erases the laboratory results the platform reads (FHIR store in memory) | `FIXED 2026-12-25 — validated on a local full stack` | `fix/oe-fhir-store-persistence` |
| DEF-056 | The AI and simulator pages answer 401 to everybody | `FIXED 2026-12-25 — validated on a local full stack` | `fix/pages-send-token` |
| DEF-050 | HL7 admissions, updates and discharges (ADT) do nothing in OpenMRS | `FIXED 2026-12-25 — validated on a local full stack`. Existing sites: restart OpenMRS once after `openmrs-init` | `fix/hl7-adt-openmrs` |
| DEF-057 | Anyone on the network can read and change laboratory data over IPv6 | `FIXED 2026-12-25 — validated on a local full stack` | `security/internal-fhir-routes` |
| DEF-058 | The hub always reports itself as degraded | `FIXED 2026-12-25 — validated on a local full stack` | `fix/hub-health` |
| DEF-059 | No laboratory result leaves by HL7 | `FIXED 2026-12-27 — validated on a local stack`. Off until the site sets `ORU_MLLP_HOST` | `feat/hl7-lab-results` |
| DEF-060 | OpenELIS makes no order from an OpenMRS laboratory order | `FIXED 2026-12-27 — validated on a local stack` — each site must give LOINC codes to its tests | `feat/openelis-orders` |
| DEF-061 | Nobody can sign in to OpenMRS after a fresh installation, until it is restarted | `FIXED 2026-12-26 — validated on a local full stack` | `fix/public-address` |
| DEF-062 | The DICOM viewer (OHIF) is a blank page | `FIXED 2026-12-26 — validated on a local full stack` | `fix/imaging-lab-erp-access` |
| DEF-063 | OpenELIS shows `{"success":true}` after a Keycloak sign-in | `FIXED 2026-12-26 — validated on a local full stack` | `fix/imaging-lab-erp-access` |
| DEF-064 | OpenELIS is reported healthy when it is dead | `FIXED 2026-12-26 — validated on a local full stack` | `fix/imaging-lab-erp-access` |
| DEF-065 | No patient ever reaches Odoo (unknown field `patient_rank`) | `FIXED 2026-12-26 — validated on a local full stack` | `fix/imaging-lab-erp-access` |
| DEF-066 | Staff who sign in to Odoo with Keycloak do not get into Odoo; anyone else can create an account | `FIXED 2026-12-27 — validated on a local stack` | `fix/odoo-access` |
| DEF-067 | Odoo is left without its set-up on a slow machine | `FIXED 2026-12-26 — validated on a local full stack` | `fix/imaging-lab-erp-access` |
| DEF-068 | The DICOM viewer says "No studies available" when the portal session is over | `FIXED 2026-12-26 — validated on a local full stack` | `fix/image-session` |
| DEF-069 | A patient without a sex never reaches OpenELIS | `FIXED 2026-12-26 — validated on a local full stack` | `fix/openelis-patient-without-sex` |
| DEF-070 | RIS, MPI and admin sign the user out after 5 minutes; a report being written is lost | `FIXED 2026-12-26 — validated on a local full stack` | `fix/staff-page-session` |
| DEF-071 | Keycloak is always reported healthy | `FIXED 2026-12-26 — validated on a local full stack` | `fix/keycloak-health-check` |
| DEF-072 | The smoke and e2e jobs of CI never test the platform | `FIXED 2026-12-26 — both jobs pass on GitHub` | `fix/ci-e2e-job` |
| DEF-073 | The admin dashboard cannot create a user | `FIXED 2026-12-27 — validated on a local stack` | `fix/admin-create-user` |
| DEF-074 | Staff other than `admin` cannot work in OpenMRS and OpenELIS; any Keycloak account can read the laboratory's patients | `FIXED 2026-12-27 — validated on a local stack` | `fix/staff-rights` |
| DEF-075 | A deactivated user stays signed in to OpenMRS and OpenELIS | `FIXED 2026-12-27 — validated on a local stack` | `fix/close-sessions` |
| DEF-076 | The Keycloak console opens with `admin` / `admin` when `.env` sets no password (T-23) | `FIXED 2026-12-27 — validated on a local stack` | `fix/admin-password` |
| DEF-077 | Orthanc does not work with `compose/overrides/production.yml` | `FIXED 2026-12-27 — validated on a local stack` | `fix/orthanc-production` |
| DEF-078 | `make up` puts Keycloak back in development mode on a site in production | `FIXED 2026-12-27 — validated on a local stack` | `fix/keep-production` |
| DEF-079 | `make up` closes the HL7 port opened with `compose/overrides/mllp-public.yml` | `FIXED 2026-12-27 — validated on a local stack` | `fix/keep-hl7-port` |
| DEF-080 | Every account of the server can read the passwords in `.env` and in the rendered Keycloak realm | `FIXED 2026-12-27 — validated on a local stack` | `fix/env-rights` |
| DEF-081 | Every account of the server can read the backups, patients included | `FIXED 2026-12-27 — validated on a local stack` | `fix/backup-rights` |
| DEF-082 | A patient registered during a hot backup is twice in OpenELIS after the restore, or missing in the MPI | `FIXED 2026-12-27 — validated on a local stack` | `fix/hot-backup-gap` |
| DEF-083 | OpenELIS loses the link between its patient and the one of OpenMRS when the laboratory saves an order | `FIXED 2026-12-27 — validated on a local stack` | `feat/openelis-orders` |
| DEF-084 | OpenMRS refuses every real result of OpenELIS (400) | `FIXED 2026-12-27 — validated on a local stack` | `feat/openelis-orders` |
| DEF-085 | The values of the laboratory results do not reach OpenMRS | `FIXED 2026-12-27 — validated on a local stack` | `feat/openelis-result-values` |
| DEF-086 | The laboratory does not see the hospital number of a patient | `FIXED 2026-12-27 — validated on a local stack` | `feat/laboratory-sees-mrn` |
| DEF-087 | Laboratory results are lost when more than 50 are validated between two cycles of the hub | `FIXED 2026-12-27 — validated on a local stack` | `feat/openelis-result-values` |
| DEF-088 | The account of a patient opens the data of the staff: HL7 messages, search of the MPI, audit logs, configuration | `FIXED 2026-12-27 — validated on a local full stack`. Software that calls these routes needs the role `internal-sync` | `security/staff-roles` |
| DEF-089 | Settings of `.env` and advice of the security checklist that change nothing; one stops the platform | `FIXED 2026-12-27 — validated on a local stack` | `fix/settings-that-exist` |
| DEF-090 | A cold backup leaves the Keycloak export out | `FIXED 2026-12-27 — validated on a real Keycloak 24` | `release/0.7.0-alpha` |
| DEF-091 | The settings and the profile switches of the dashboard change nothing | `FIXED 2026-12-31 — validated on a local stack` | `fix/dashboard-settings` |
| DEF-092 | After a power cut, OpenELIS stays dead when its database starts later than itself | `FIXED 2026-12-31 — validated on a local stack` | `fix/power-cut` |
| DEF-093 | An application that is down for more than a few minutes misses the patients, the orders and the results of that time | `FIXED 2026-12-31 — validated on a local stack` | `fix/power-cut` |
| DEF-094 | An analysis of the AI controller that a restart interrupts stays "running" for ever | `FIXED 2026-12-31 — validated on a local stack` | `fix/power-cut` |
| DEF-095 | An image that arrives while the hub or the AI controller is down is never announced | `FIXED 2026-12-31 — validated on a local stack` | `fix/power-cut` |
| DEF-096 | A series of several images is analysed as soon as its first image arrives | `FIXED 2026-12-31 — validated on a local stack` | `fix/whole-series` |
| DEF-097 | A backup is not enough to have the site back on another machine | `FIXED 2026-12-31 — validated on a local stack` | `fix/restore-empty-machine` |
| DEF-098 | A site without any module starts all of them | `FIXED 2026-12-31 — validated on a local stack` | `fix/restore-empty-machine` |
| DEF-099 | The server keeps a second copy of each analysed image for ever | `FIXED 2026-12-31` | `fix/long-run` |
| DEF-100 | A morning of images starts every analysis at once | `FIXED 2026-12-31` | `fix/long-run` |
| DEF-101 | The Java applications can take more than the memory of the server | `FIXED 2026-12-31` | `fix/long-run` |
| DEF-102 | A laboratory result is in the record twice after a lost answer | `FIXED 2026-12-31` | `fix/long-run` |
| DEF-103 | The database of Odoo is open to the whole network | `FIXED 2026-12-31 — validated on a local stack` | `fix/odoo-master-password` |
| DEF-104 | Odoo has the accounts and the data of its demonstration | `FIXED 2026-12-31 — validated on a local stack` | `fix/odoo-master-password` |
| DEF-105 | A long queue of deliveries holds up the new patients, orders and results | `FIXED 2026-12-31` | `fix/hub-backlog` |
| DEF-106 | HL7 messages that nobody received are shown as sent | `FIXED 2026-12-31` | `fix/hub-backlog` |
| DEF-107 | A result that is not saved to the PACS makes its analysis fail | `FIXED 2026-12-31` | `fix/hub-backlog` |
| DEF-108 | An exam stopped in OpenMRS is still to be done in the RIS | `FIXED 2026-12-31` | `fix/stopped-orders` |
| DEF-109 | The RIS does not show the hospital number, and the times are in UTC | `FIXED 2026-12-31` | `fix/stopped-orders` |
| DEF-110 | The patient portal says things that are not true | `FIXED 2026-12-31` | `fix/portal-appointments` |
| DEF-111 | A patient corrected in OpenMRS keeps the old name everywhere else | `FIXED 2026-12-31` | `fix/openelis-patient-identity` |
| DEF-112 | The patients of an OpenMRS that is already in use are not all sent | `FIXED 2026-12-31` | `fix/openelis-patient-identity` |
| DEF-113 | In OpenELIS, the person to contact takes the place of the patient | `FIXED 2026-12-31` | `fix/openelis-patient-identity` |
| DEF-114 | In OpenELIS, the day and the month of a birth date are exchanged | `FIXED 2026-12-31` | `fix/openelis-patient-identity` |
| DEF-115 | A patient or a result that OpenELIS saves while its FHIR store is down never reaches OpenMRS | `FIXED 2026-12-31` | `fix/openelis-patient-identity` |
| DEF-116 | An imaging report goes to the patient who has the hospital number now | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-117 | An HL7 message can go to the wrong patient | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-118 | In the RIS, a report can be saved on the exam of another patient | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-119 | An HL7 comment or a test without a result is left out without a word | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-120 | The recommendation of the radiologist does not reach OpenMRS | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-121 | A result validated after a merge in OpenMRS never reaches it | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-122 | The old number of a merged patient leads nowhere in the MPI | `FIXED 2026-12-31` | `fix/right-chart` |
| DEF-123 | After a merge in OpenMRS, the imaging reports are missing | `FIXED 2027-01-01` | `fix/right-chart` |
| DEF-124 | A result sent by HL7 can have no laboratory number | `FIXED 2027-01-01` | `fix/specimen-first` |
| DEF-125 | Any program of the platform can take the server through the Docker socket proxy | `FIXED 2027-01-01` | `security/docker-relay` |
| DEF-126 | An AI image can read and change the images and the results of every patient | `FIXED 2027-01-01` | `security/ai-images-without-network` |
| DEF-127 | The MPI does not know that two patients were merged in OpenMRS | `FIXED 2027-01-01` | `fix/follow-openmrs-merges` |
| DEF-128 | A patient whose name is not French never reaches the laboratory | `FIXED 2027-01-02` | `fix/openelis-names` |
| DEF-129 | After a merge in OpenMRS, results are missing on the patient portal | `FIXED 2027-01-02` | `fix/portal-after-merge` |
| DEF-130 | An AI image can read and change the files of the other analyses | `FIXED 2027-01-02` | `security/ai-own-files` |
| DEF-131 | The logs have the names and the numbers of the patients | `FIXED 2027-01-02` | `security/logs-without-patients` |
| DEF-132 | The dashboard says that all is well when OpenMRS, OpenELIS, Odoo or the imaging is down, and nobody is told | `FIXED 2027-01-02` | `fix/dashboard-every-service` |
| DEF-133 | A backup without one of the databases ends like a good one | `FIXED 2027-01-02` | `fix/backup-without-a-database` |
| DEF-134 | Nobody can sign in to OpenMRS after its database was away at the wrong moment, and Docker says that it is healthy | `FIXED 2027-01-02` | `fix/openmrs-without-its-rest-api` |
| DEF-135 | In Odoo, the history of a record, printing and the import of a file do not work on the address of the site | `FIXED 2027-01-02` | `fix/odoo-addresses` |
| DEF-136 | A file of more than 1 MB is refused: an X-ray in Orthanc Explorer, a scanned letter in OpenMRS | `FIXED 2027-01-02` | `fix/odoo-addresses` |
| DEF-137 | An image deleted from Orthanc holds the AI analyses of the next ones for five minutes | `FIXED 2027-01-02` | `fix/odoo-addresses` |

`OPEN` = broken on `master` today (e2e `xfail` markers reference these IDs).
Closing a defect requires V-01's live validation, not just merged code.

---

## Archive

| File | What it was | Superseded by |
|---|---|---|
| [archive/1_Cohesion_Transformation_Plan.md](archive/1_Cohesion_Transformation_Plan.md) | Initial cohesion/transformation plan | REMEDIATION_PLAN.md |
| [archive/2_Plan_enhance_openhis.md](archive/2_Plan_enhance_openhis.md) | Early enhancement plan | 4_TODO_list.md |
| [archive/3_Enhance_structure_for_clarity.md](archive/3_Enhance_structure_for_clarity.md) | Repo restructuring plan (executed) | — |
| [archive/5_test_coverage.md](archive/5_test_coverage.md) | Test-coverage push (executed) | tests/ layout + CI |
| [archive/6_uniform_auth.md](archive/6_uniform_auth.md) | Auth unification plan (executed) | `openhis_sdk.auth` |
| [archive/FEATURES.md](archive/FEATURES.md) | Feature inventory snapshot | docs/explaining_the_project/ |
