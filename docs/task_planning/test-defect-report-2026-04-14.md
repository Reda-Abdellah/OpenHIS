# Test Suite Defect Report — 2026-04-14

Generated during unit-test stabilisation pass on branch `working_on_MPI`.

---

## Summary

| Category | Count |
|---|---|
| Tests passing (excl. MPI) | 271 |
| Tests skipped (auth — DEV_MODE) | 3 |
| Tests xfailed (known defect) | 1 |
| MPI tests blocked (no PostgreSQL) | 10 |
| Defects found in service logic | 3 |

### Update 2026-04-19 — live-stack verification pass

Ran a full, running-stack verification starting from the portal
(`localhost/`) with a dedicated e2e test user (`openhis-e2e`) and a new
`e2e-test-sa` service-account client (admin role, `openhis-platform`
audience mapper). Result: **331 passed, 74 skipped, 2 xfailed** across
`tests/unit` + `tests/integration`.

New items discovered and addressed — details in the sections below:

- **DEF-001 regression in integration tests** (`test_lab_result_flow.py`)
  — 4 tests failed because they did not mock the Keycloak token endpoint.
  Same root cause as DEF-001. Test adaptation applied (shared
  `_mock_keycloak_token()` helper) — all 4 now pass.
- **New coverage**: `test_admin_events.py` (3 tests) and
  `test_admin_identity.py` (9 tests) added for the two zero-coverage
  routers flagged in the Coverage Gaps section.
- **Live observation (informational, not a defect)**: Integration Hub
  reports `openmrs: down, openelis: down, odoo: up` because the
  OpenMRS/OpenELIS FHIR `/metadata` endpoints require authentication and
  return 302 (redirect to login) to the hub's service-account bearer. The
  `odoo` adapter uses `/web/health` (no auth) and reports up. This is
  consistent with DEF-001 — `health_check()` cannot disentangle "Keycloak
  down" from "upstream down" or "upstream rejects our token" — and needs
  the same unauthenticated-probe fix.

### Portal walkthrough (2026-04-19) — per-service findings

Exercising each tile from the portal (`localhost/`) with an
`admin`-role bearer token:

| Service | UI | Feature endpoints | Verdict |
|---|---|---|---|
| Admin Dashboard | SPA loads (`<title>Admin Dashboard</title>`) | `/api/registry`, `/api/audit`, `/api/announcements`, `/api/config`, `/api/services`, `/api/events/recent`, `/api/profiles/active` all 200 | **OK** |
| Analytics | SPA loads (`<title>Analytics</title>`) | All `/api/metrics/*` + `/api/export/*` return **503 "KEYCLOAK_URL missing"** | **DEF-007** |
| Integration Hub | API-only (SPA 404 — expected) | `/api/platform/status`, `/api/atomfeed/status`, `/api/atomfeed/trigger`, `/api/events/report-final`, `/fhir/metadata`, `/api/registry`, `/api/audit` all 200 | **OK** |
| HL7 Gateway | SPA loads (`<title>HL7 Gateway</title>`) | `POST /api/send/adt` + `POST /api/send/oru` succeed; outbound messages persisted to `/api/messages`; stats roll up correctly | **OK** with minor **DEF-008** |
| OpenELIS | — | Every path under `/OpenELIS-Global/` returns 302→itself (**redirect loop**); FHIR R4 endpoints also caught in the loop | **DEF-006** |
| MPI | API-only | `POST /api/patients` creates master record; `GET /api/patients`/`/api/crossref`/`/api/audit` all 200 | **OK** |
| OpenMRS, Orthanc, OHIF, Odoo, Patient Portal | Reachable (loaded via root probes, not role-traversed) | not deep-probed this pass | — |

---

## Defects in Service Logic

---

### DEF-001 — `health_check()` adapters require a Keycloak token  *(CLOSED — validated live 2026-07-10, V-01)*

**Affected service:** `services/integration-hub/`  
**Files:** `app/services/openmrs.py`, `app/services/openelis.py`  
**Symptom:** `GET /api/health` returns `status: "degraded"` even when all upstream services
are reachable, if Keycloak is unavailable.  
**Root cause:** `health_check()` calls `_auth_headers()` → `get_service_token()` before
hitting the upstream FHIR `/metadata` endpoint. If the Keycloak token endpoint is
unreachable, the health check returns `False` regardless of upstream availability.  
**Impact:** Health monitoring cannot distinguish between "Keycloak is down" and
"upstream service is down". Oncall will receive false-positive degraded alerts.  
**Fix direction:** `health_check()` should probe the upstream's public `/metadata`
endpoint without an Authorization header (FHIR metadata is always public) or use a
dedicated unauthenticated health probe.  
**Test adapted:** `test_hub_health.py::TestHealth::test_health_status_ok_when_all_upstreams_up`
now mocks the Keycloak token endpoint alongside the upstream endpoints to reflect the
current (defective) behaviour.

**Resolution applied in code 2026-06-12:** `health_check()` in the OpenMRS and
OpenELIS adapters now probes upstream liveness **without** fetching a Keycloak
token, so "Keycloak down" can no longer masquerade as "upstream down". Unit and
integration tests updated (`test_hub_health.py`, `test_lab_result_flow.py`);
the e2e suite no longer treats a `degraded` hub as expected. Status: fixed in
code 2026-06-12 — pending live `make e2e` confirmation.

---

### DEF-002 — Admin registry mutations are not audited  *(CLOSED — validated live 2026-07-10, V-01)*

**Affected service:** `services/admin/`  
**Files:** `routers/registry.py`, `routers/audit.py`  
**Symptom:** `POST /api/registry` and `DELETE /api/registry/{name}` succeed but produce
no entries in `audit_log`. The `GET /api/audit` endpoint is present and functional but
is never written to by any mutation path.  
**Root cause:** No audit-write call exists in the registry router (or any other write
router). The audit table is read-only from the API perspective.  
**Impact:** Operations team cannot trace who registered or removed services. Violates the
OpenHIS audit contract for write operations.  
**Fix direction:** Add an `_audit(db, action, detail)` helper and call it in every write
handler (`register_service`, `deregister_service`, `enable_profile`, `disable_profile`).  
**Test status:** `test_admin_audit.py::test_audit_log_records_registry_post` marked
`xfail` with this defect reference; will auto-promote to FAILED if fixed.

**Resolution applied in code 2026-06-12 (T-03):** every admin write handler
(registry, profiles, identity, config, announcements, platform) now requires
auth + roles and writes an audit row; a `patient.synced` bus consumer
(`services/admin/bus_consumer.py`) bridges bus events into the admin audit log
(S1.7). Unit coverage in `tests/unit/admin/test_admin_audit_mutations.py`,
`test_admin_bus_audit.py` and `test_admin_auth_enforcement.py`; the S1.7 e2e
xfail marker was removed. Status: fixed in code 2026-06-12 — pending live
`make e2e` confirmation.

---

### DEF-004 — `matcher.find_candidates` self-filters when ids are absent  *(FIXED 2026-07-09 — guard `pid is not None` added; xfail promoted to a hard assertion)*

**Affected service:** `services/mpi/`
**Files:** `matcher.py:66-69`
**Symptom:** `find_candidates(query, pool)` returns an empty list whenever the
query patient and pool entries all have `id is None`, even when demographic
scores are well above threshold.
**Root cause:** The self-exclusion guard is `if p.get("id") == pid: continue`.
When both sides are `None`, the equality check is `True`, evicting every
candidate.
**Impact:** Production paths that load pools from the DB are unaffected (every
row has a UUID). However, any caller passing a not-yet-persisted candidate
(e.g. a sync handler that wants to check an inbound payload against the DB
without first inserting it) will silently get an empty match list — an MPI
that quietly fails to flag duplicates.
**Fix direction:** `if pid is not None and p.get("id") == pid:`.
**Test status:** `tests/unit/mpi/test_matcher.py::test_find_candidates_pool_without_ids_does_not_self_filter_query`
captures the regression as `xfail`; will auto-promote to PASSED when the guard is added.

---

### DEF-006 — OpenELIS stuck in a 302 redirect loop  *(RESOLVED 2026-04-19)*

**Affected service:** `OpenELIS-Global` (containerised LIS behind nginx)
**Observed on:** 2026-04-19, live stack.
**Symptom:** Every request under `/OpenELIS-Global/` (including `/`,
`/LoginPage.do`, `/Home.do`, `/fhir/R4/metadata`, `/fhir/R4/Patient`)
returns `HTTP 302` with `Location: http://localhost/OpenELIS-Global/`.
A `JSESSIONID` cookie is set on the first hop, but the servlet never
serves any content — following the redirect just loops.
**Impact:**
 - Lab techs cannot open the LIS from the portal.
 - Integration Hub's `openelis` adapter correctly reports `down` because
   `/metadata` never returns 200 — so no lab orders flow OpenMRS → OpenELIS
   and no results flow OpenELIS → OpenMRS.

**Actual root cause (was not the `X-Forwarded-*` hypothesis):** The
`OpenELIS-Global` Spring context fails to start because Spring Security
makes a **synchronous, one-shot OIDC discovery call** at context init
(`ClientRegistrations.fromOidcIssuerLocation`) against
`http://localhost/keycloak/realms/openhis/.well-known/openid-configuration`.
If the first call is reset (common during `docker compose up` when nginx
and Keycloak are still warming up), the context is permanently dead —
Tomcat then falls back to the bundled `ROOT.war`, whose sole behaviour
is `302 → /OpenELIS-Global/`, producing the redirect-loop fingerprint
against every path, including paths that SecurityConfig marks as public
(`/rest/open-configuration-properties`, `/health/status`).

**Fix applied:** `infra/openelis/entrypoint-wrapper.sh` now polls the
OIDC discovery URL (resolved via the JVM-hosts `localhost → GATEWAY_IP`
override) and blocks Tomcat launch until it returns `HTTP 200`. Timeout
is 180s with a non-fatal warning fallback. Confirmed via
`docker restart openhis-openelis-1`: context deploys cleanly, public
paths return 200, FHIR endpoint responds 200 with a CapabilityStatement
under HTTP Basic auth.

**Test status:** `tests/e2e/test_s01_patient_identity.py::test_s1_6`
was originally xfailed on DEF-006. With DEF-006 resolved, the remaining
blocker is **DEF-010** (see below). xfail reason updated accordingly.
Smoke-level check still TODO: `GET /OpenELIS-Global/fhir/metadata`
(note: `/fhir/`, not `/fhir/R4/`) returns 200 with Basic auth.

---

### DEF-011 — hub↔OpenMRS FHIR sync rejected under oauth2login SSO  *(CLOSED — validated live 2026-07-10, D-01)*

**Affected services:** `integration-hub` ↔ OpenMRS (emr profile)
**Symptom:** Every hub FHIR call to OpenMRS (`GET/POST /openmrs/ws/fhir2/R4/*`)
returns `302 → /openmrs/oauth2login` — with the hub's Keycloak bearer token
AND with Basic `admin` credentials. The OpenMRS→OpenELIS order routing
(`omrs→oe`) and the report push (`oe→omrs`, `report-final` webhook) therefore
never produce an ok-audit row.
**Root cause:** the `oauth2login` module (1.5.0) replaces OpenMRS
authentication entirely with the browser OIDC login flow. It is a *login*
module, not a resource server: it neither validates bearer tokens nor lets
Basic auth through for REST/FHIR, so no machine-to-machine call can pass.
The June-2026 hub refactor switched the adapters from Basic to Keycloak
bearer tokens under the assumption the module would accept them — that
assumption was never live-validated until V-01.
**Fix applied (D-01, 2026-07-10):** the oauth2login module ALREADY ships a
machine-token path — `OAuth2ServiceAccountFilter` validates
`Authorization: Bearer <JWT>` signatures against `oauth2.properties`
`keysUrl` — but requires a pre-existing OpenMRS user matching the token's
`preferred_username` (`service-account-<client>` for Keycloak
client-credentials tokens). A new one-shot `openmrs-init` container
(emr profile) idempotently provisions that user
(`infra/openmrs/init/10-service-accounts.sql`, password-less like the
built-in `daemon`). Additionally, lab-result reads moved to OpenELIS's
backing FHIR store (its own servlet doesn't serve DiagnosticReport), so
the full oe→omrs chain now runs: e2e S2.4 and S2.6 pass live (seeded
report → hub poll → OpenMRS push → audit `result_routed ok`).
Residual (not defects): fhir2 does not support POST ServiceRequest
(S2.5 stays a documented seed-gap xfail) and pushed codes must map to
dictionary concepts.

**Original fix direction (for reference):** either (a) an OpenMRS-side token filter that
introspects Keycloak bearer tokens for `/ws/fhir2/*` (resource-server
behavior), or (b) a module configuration exempting the FHIR path for an
allowlisted machine identity, network-restricted to `openhis-net`.
**Test status:** `tests/e2e/test_s02_lab_flow.py` S2.4/S2.5/S2.6 carry
`xfail(DEF-011)` markers; they auto-promote when the fix lands.

---

### DEF-012 — OpenELIS FHIR façade 500s on every search/write without a backing FHIR store  *(CLOSED — oe-fhir-store HAPI shipped in the laboratory profile, validated live 2026-07-10)*

**Affected services:** OpenELIS (laboratory profile) ↔ `integration-hub`
**Symptom:** `GET /OpenELIS-Global/fhir/Patient` (any search form: bare list,
`identifier=`, `family=`) returns `500 OperationOutcome "Error searching
Patients"`. OE logs show `FhirUtil.forwardSearchToFhirStore: I/O error while
calling FHIR store: null`. `/fhir/metadata` still returns 200.
**Root cause:** OpenELIS Global 2's FHIR module is a façade over an external
FHIR store: every search/write is forwarded to
`org.openelisglobal.fhirstore.uri`. That property is empty in
`infra/openelis/extra.properties.j2` (restored from the pre-June baseline
during the salvage). The study branch pointed it at a HAPI `fhir-local`
container — stripped as CDS plumbing, but it is in fact a hard requirement
for OE's FHIR surface to function at all.
**Blocks:** live confirmation of DEF-010 (the hub's patient.synced → OE
upsert chain is implemented and observably runs — consumer fires, MPI reads
return 200, the OE POST is attempted and retried per ADR-0005 — but the OE
write itself 500s).
**Fix direction:** reintroduce a HAPI FHIR JPA container in the laboratory
profile as *platform* infrastructure (OE's FHIR store), point
`fhirstore.uri` at it in `extra.properties.j2`, and restrict its nginx route
to the compose subnet. This is the study branch's `fhir-local` design minus
the CDS framing.
**Test status:** `tests/e2e/test_s01_patient_identity.py::test_s1_6` carries
`xfail(DEF-012)`; auto-promotes when the store lands.

---

### DEF-010 — Hub has no `patient.synced` bus consumer; MPI-created patients are not pushed to OpenELIS  *(CLOSED — validated live 2026-07-10: consumer → MPI resolve → OE upsert lands in clinlims; e2e S1.6 asserts it)*

**Affected service:** `services/integration-hub/app/worker.py`
**Surfaced while resolving:** DEF-006 (OpenELIS redirect loop) on 2026-04-19.
While fixing DEF-006 we confirmed the OpenELIS FHIR endpoint is healthy
and the adapter now reaches it, but the S1.6 e2e (`test_s1_6_openelis_roundtrip`)
still cannot pass because the feature it asserts does not exist.

**Symptom:** A master patient created via `POST /mpi/api/patients`
publishes a `patient.synced` event on the bus, but no downstream service
consumes it to push the Patient into OpenELIS. The hub's only patient
flow is its poll loop against OpenMRS (`openmrs.get_recent_patients()` →
`openelis.upsert_patient()`), so MPI-native patients are invisible to OE.

**Impact:** Patient records created in MPI (portal registration, admin
registry) never land in OpenELIS, so lab techs cannot search them. For
V&V this means Scenario 1.6 cannot pass without an OpenMRS seed.

**Fix direction:** Add a `patient.synced` consumer in the hub that
builds a FHIR Patient from the MPI payload and calls
`openelis.upsert_patient`. The consumer should be idempotent (search by
master identifier first) and audit as `direction="mpi→oe"`.

**Related collateral fix already shipped:** `integration-hub` adapter
URL corrected from `{OPENELIS_URL}/fhir/R4` to
`{OPENELIS_URL}/OpenELIS-Global/fhir`, and authentication switched from
Keycloak bearer to HTTP Basic using `OPENELIS_USER`/`OPENELIS_PASSWORD`
(see `compose/base.yml`, `.env.example`, hub `openhis.service.json`).
OpenELIS does not validate Keycloak tokens on its FHIR chain, so Bearer
was always rejected with a 302 to `/oauth2/authorization/localhost`.

**Resolution applied in code 2026-06-12 (publish path):** MPI REST routes
(`POST /api/patients`, `PATCH /api/patients/{pid}`, merge) now publish
`patient.synced` after commit via `services/mpi/bus.py` (fire-and-forget;
publish failures never fail the API request), so downstream consumers — the
admin audit bridge in particular (S1.7) — hear about REST-created patients.
Status: fixed in code 2026-06-12 — pending live `make e2e` confirmation.
**Still open:** the hub-side `patient.synced` → `openelis.upsert_patient`
consumer described in *Fix direction* does not exist yet, so S1.6 remains
xfailed under this defect.

---

### DEF-007 — Analytics service refuses every feature call: "KEYCLOAK_URL missing"  *(CLOSED — validated live 2026-07-10, V-01)*

**Affected service:** `services/analytics/`
**Observed on:** 2026-04-19, live stack.
**Symptom:** Every analytics feature endpoint — `/api/metrics/summary`,
`/api/metrics/trends`, `/api/metrics/{domain}`, `/api/metrics/refresh`,
`/api/export/{domain}` — returns
`HTTP 503 {"detail":"Identity provider not configured (KEYCLOAK_URL missing)"}`
while `/api/health` returns 200 with `status: ok`. Token validity is
never checked: the service returns 503 before looking at the bearer.
**Impact:** The analytics dashboard and CSV exports are entirely
non-functional in the running stack. Coverage gap flagged in the
previous pass missed this because no test exercised the feature routes.
**Root cause:** The analytics container is started without
`KEYCLOAK_URL`. The runtime fails closed: at request time it checks
`if not KEYCLOAK_URL: raise HTTPException(503, ...)` rather than at
startup via the shared env-var guard pattern (which should exit with
"FATAL: missing required env vars" per `CLAUDE.md`).
**Fix direction:**
  a. Wire `KEYCLOAK_URL` into the analytics service in the running
     compose profile (and `openhis.service.json` `env.required`).
  b. Enforce the startup guard so the container refuses to start when a
     required env var is missing (per service contract). A 503 loop is
     worse than a failed boot because the portal card looks alive.
**Test status:** covered indirectly by the 503 guard in existing tests,
but no live test catches this misconfiguration. Add an integration smoke
check: `GET /analytics/api/metrics/summary` with a valid bearer returns
200 (not 503).

**Resolution applied in code 2026-06-12:** both fix directions landed —
`KEYCLOAK_URL` is wired into the analytics container
(`compose/profiles/analytics.yml`) and declared in `env.required` of the
service manifest, and `services/analytics/main.py` now enforces the startup
env-var guard so the container refuses to boot instead of 503-looping. The
S8.3–S8.6 e2e xfail markers were removed. Status: fixed in code 2026-06-12 —
pending live `make e2e` confirmation (the analytics container must be
recreated to pick up the new env wiring).

---

### DEF-008 — HL7 outbound messages: patient identifiers not persisted  *(CLOSED — validated live 2026-07-10, V-01)*

**Affected service:** `services/hl7/`
**Observed on:** 2026-04-19, live stack.
**Symptom:** `POST /api/send/adt` with `{mrn, first_name, last_name, ...}`
and `POST /api/send/oru` with `{mrn, ...}` both succeed (HTTP 200,
status=sent) and the raw HL7 ER7 is generated correctly, but the row
stored in `messages` has `patient_id=""` and `patient_name=null`. The
inbound-message history browser advertised in the portal card therefore
shows outbound messages without any patient correlation.
**Impact:** Low — messaging itself works; only the audit/history view
is impaired. Operators cannot filter by MRN.
**Root cause:** The outbound persister only records MSH-level fields
(`sending_app`, `msg_type`, `control_id`, `direction=outbound`,
`status=sent`) and skips the PID parse step that the inbound path uses.
**Fix direction:** share the PID-parser between inbound and outbound
store paths (or populate `patient_id` and `patient_name` directly from
the request model before rendering the ER7).
**Test status:** no unit test covers this assertion. Add a test in
`tests/unit/hl7/` that POSTs ADT^A04 and asserts the persisted row has
`patient_id == mrn`.

**Resolution applied in code 2026-06-12:** the outbound store paths
(`routers/send.py` for ADT/ORU/ORM and the bus-consumer `_log_outbound`)
now derive `patient_id`/`patient_name` via the shared PID parser; flat and
nested patient request bodies are both normalised. Unit coverage added in
`tests/unit/hl7/test_main.py::TestOutboundPatientPersistence`; the S7.7 e2e
xfail marker was removed. Status: fixed in code 2026-06-12 — pending live
`make e2e` confirmation.

---

### DEF-026 — RIS: a report created as FINAL skips the finalisation steps  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/ris/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** `POST /api/reports` with `status=FINAL` stores a final report
with `finalized_at=null`, leaves its order open and never notifies the
integration hub. `PUT` with `status=FINAL` does all three.
**Root cause:** the finalisation steps were written inline in the `PUT`
handler only.
**Fix:** `_finalize()` in `routers/reports.py` is the only place where a
report becomes FINAL; both routes call it in their own transaction.
**Tests:** `tests/unit/ris/test_reports.py::test_finalisation_has_the_same_effects_on_every_route`.

---

### DEF-027 — RIS: a FINAL report can be silently rewritten  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/ris/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** `PUT /api/reports/{id}` changes the text of a FINAL report, or
sends it back to DRAFT, with no trace of the previous text.
**Root cause:** no status check on update. The `ADDENDUM` status existed, but
only as a convention of the front-end, which rewrote `impression` through the
same `PUT` and then unlocked every field again.
**Fix:** `PUT` answers 409 on a FINAL or ADDENDUM report; the check and the
write share one write transaction. Corrections go through
`POST /api/reports/{id}/addendum` `{"text": …}`, stored with author and time
in the new `report_addenda` table (created by `init_db()` on existing
databases). The report row is never rewritten. Reads list the addenda in
`addenda` and append them to `impression`, in the format the front-end already
used. `ADDENDUM` can no longer be set through `POST` or `PUT`.
**Tests:** `tests/unit/ris/test_reports.py` (`test_final_report_cannot_be_rewritten`,
`test_save_racing_with_a_finalisation_is_refused`, `test_addendum_*`,
`test_existing_database_gains_the_new_tables`).

---

### DEF-028 — RIS: the report author is whatever the caller says  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/ris/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** `radiologist` is copied from the request body, so a report can be
signed with somebody else's name.
**Fix:** the author comes from the token on creation, and again on
finalisation (whoever finalises signs), as `Display Name (login)`, or the
login alone when the account has no name. `radiologist` in a body is ignored;
the front-end field is read-only.
**Tests:** `tests/unit/ris/test_auth_roles.py::test_report_author_*` and
`test_report_is_signed_by_whoever_finalises_it` (real JWT validation).

---

### DEF-029 — RIS: notifications to the hub are lost  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/ris/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** a report finalised while the hub is down never reaches the
patient record, and nothing says so.
**Root cause:** `_notify_fhir_report` made one attempt and swallowed every
error. It also sent no token, while `POST /api/events/report-final` requires
the `radiologist` or `admin` role since T-06: every notification was answered
401, hub up or not.
**Fix:** the notification is stored in the finalisation transaction (new
`hub_notifications` table), sent with the RIS service-account token, and
retried by the existing background loop (`POLL_INTERVAL_S`) until the hub
answers 2xx. Addenda are notified the same way. Each failure is logged as an
error, `/api/health` reports `hub_notifications_pending`, and the report shows
a warning (`hub_delivery_failing`). The hub can read the report back with its
`internal-sync` role: `GET /api/reports/{id}` was missing, and
`/api/reports/order/{id}` refused that role.
**Role:** `service-account-ris-sa` gets the `internal-sync` realm role, which the
hub requires (like `orthanc-sa` and `hl7-sa`). Existing sites must add it in the
Keycloak console: until then the hub answers 403 and notifications stay stored.
**Tests:** `tests/unit/ris/test_reports.py` (DEF-029 section) and
`tests/unit/ris/test_auth_roles.py::test_hub_service_account_can_read_a_report`.

---

### DEF-016 — Hub: items that could not be delivered are lost, some audited "ok"  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/integration-hub/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** a patient, lab order, result, imaging study or AI result that
OpenMRS, OpenELIS, Odoo or the MPI refuses, or that arrives while they are
down, never gets there. The retry queue stays empty. Pushes from the event
handlers and to Odoo are audited "ok" although nothing was written.
**Root cause:** the adapters caught every exception and returned
`None`/`False`/`[]`, which the callers did not check (T-14). The worker marked
an item as seen before sending it. The retry queue was in memory only, and
webhooks were acknowledged before anything was stored. If Redis was down when
the hub started, the bus consumer groups were never created.
**Fix:** adapters raise (health checks excepted). Every write goes through
`app/delivery.py`, which audits the real outcome and marks an item as
delivered only after success. Failures go to a retry queue kept in the audit
database, so a restart does not lose them: 5 retries over about 8 minutes,
then a `retry_exhausted` row. Exhausted items stay in the queue until an admin
calls `POST /api/atomfeed/trigger`. Webhook events are stored before the 2xx.
An unreachable source is audited as `poll_error`, once per outage. `app/bus.py`
creates the consumer groups at the first publish if it could not at startup.
**Limits:** delivery is at-least-once, so an answer lost after the target has
written can still duplicate a lab result in OpenMRS or a patient in OpenELIS.
The poll reads the latest 100 patients, 100 orders and 50 results, with no
cursor: an item pushed out of that window while the hub is stopped is missed.
**Imaging studies:** the fhir2 module of OpenMRS has no ImagingStudy resource, so
the "ok" that S3.5 waited for was one of the false ones. The hub now records
`not_supported` once per series and does not try again. The study stays in Orthanc.
**Tests:** `tests/unit/integration-hub/test_adapters_raise.py`,
`test_delivery_retry.py`, `test_bus_consumer_patient_synced.py`,
`test_hub_bus_ensure_stream.py::test_groups_are_created_when_redis_was_down_at_boot`.

---

### DEF-017 — Hub: radiology reports are filed empty, under an unknown patient  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/integration-hub/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** after a report is finalised in the RIS, the hub sends OpenMRS a
DiagnosticReport with no conclusion and the subject `Patient/unknown`, and
audits it "ok" whatever OpenMRS answers.
**Root cause:** the hub read the report from the RIS without a token, ignored
the 401, and used the event itself, which only carries ids, as the report. It
also looked for the patient in `ehr_patient_id`, a field the RIS does not have
(it is `mrn`), and fell back to a placeholder.
**Fix:** `app/routers/events.py` reads the report with the hub's
service-account token at every attempt, and finds the patient in OpenMRS by
MRN. No match, or several, is a failure, audited and retried. Each RIS report
has one DiagnosticReport: OpenMRS chooses its own ids and keeps no external
identifier, so the hub stores the link (`app/db/report_ids.py`) and updates the
report after an addendum or a repeated event. `POST /api/events/report-final`
also accepts `internal-sync`.
**Still required outside the hub:** the RIS must let `internal-sync` read
`/api/reports/order/{id}` (DEF-029), and `service-account-ris-sa` needs the
`internal-sync` role in the realm. Until then the hub's failures are visible
in its audit log.
**Settled by DEF-044:** the concept OpenMRS requires in `DiagnosticReport.code`,
and conclusions longer than 1024 characters.
**Tests:** `tests/unit/integration-hub/test_report_final.py`,
`test_hub_auth_gates.py`.

---

### DEF-003 — MPI unit tests require a live PostgreSQL connection

**Affected tests:** `tests/unit/mpi/`  
**Files:** `tests/unit/mpi/conftest.py`  
**Symptom:** All 10 MPI unit tests error with `psycopg2.OperationalError: connection refused`
when PostgreSQL is not running locally.  
**Root cause:** The MPI conftest directly connects to PostgreSQL (`postgresql://mpi:mpi@localhost:5432/mpi_test`)
and runs `DROP TABLE` / `CREATE TABLE` DDL — this is integration-test behaviour, not
unit-test behaviour. The MPI service uses PostgreSQL as its database, but the tests
were placed under `tests/unit/` without mocking the database layer.  
**Impact:** `pytest tests/unit` cannot run clean in a developer environment without a
running PostgreSQL instance. CI `unit` stage will fail without a Postgres sidecar.  
**Fix direction (options):**  
  a. Move `tests/unit/mpi/` to `tests/integration/mpi/` (correct classification).  
  b. Refactor the MPI `database.py` layer so tests can swap in an in-memory SQLite
     database (requires abstracting the PostgreSQL-specific DDL).  
  c. Add a `pytest.mark.skipif` guard: skip when `MPI_DATABASE_URL` env var is absent
     or when the connection fails, so the suite degrades gracefully.  
**Current workaround:** Pass `--ignore=tests/unit/mpi` when PostgreSQL is not available.

**Resolution applied 2026-04-19 (option c):** `tests/unit/mpi/conftest.py` now
probes the configured DSN at import time. When unreachable it sets a module-level
`requires_pg` skip marker and the autouse `fresh_db` fixture skips the test with
a clear reason. Pure-logic tests (`test_matcher.py`) opt out via
`pytestmark = pytest.mark.no_db` and run unconditionally. `pytest tests/unit/mpi`
on a developer machine without Postgres now reports `23 passed, 71 skipped,
1 xfailed` instead of 10 errors.

---

### DEF-030 — The secrets written by `opm init` never reach the containers  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** every deployment started with `make up`, `opm up` or
`docker compose -f compose/base.yml …`
**Symptom:** the stack runs on the public default passwords whatever `.env`
says. On a stack set up with `opm init`, the client secrets in the Keycloak
realm differ from the ones the services hold, so service-account logins fail.
**Root cause:** Compose resolves `.env` in the project directory, which is the
folder of the first `-f` file (`compose/`), not the working directory. Checked
with Compose 2.20.3, 2.38.2 and 5.8.1.
**Fix:** `compose/.env` is a link to `../.env`. `opm demo-render` now refuses to
render a realm that contradicts an existing `.env`.
**Upgrade:** volumes created before the fix hold the default passwords: see
[upgrading-to-0.7.md](../upgrading-to-0.7.md).
**Tests:** `tests/unit/platform/test_env_wiring.py`

---

### DEF-031 — Shared Postgres cannot initialise with the generated `.env`  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `infra/postgres/init-databases.sh`
**Symptom:** with `POSTGRES_USER=openhis` (the value `opm init` writes) the
container exits with `database "openhis" does not exist`; the `mpi` service
cannot log in when `MPI_DB_PASS` is set. Hidden until now by DEF-030.
**Root cause:** no `--dbname`, grants to a hardcoded `orthanc` role, and the
`mpi` password hardcoded to `mpi`.
**Fix:** connect to `POSTGRES_DB`, drop the redundant grants (the user owns
those databases), take the password from `MPI_DB_PASS`.
**Tests:** `tests/unit/platform/test_env_wiring.py`

---

### DEF-032 — nginx exits when one of its upstreams does not exist  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `infra/nginx`, `platform/nginx_gen.py`
**Symptom:** `host not found in upstream "openmrs:8080"`, in a loop: for good on
a partial profile, and for several minutes on each first boot, while OpenELIS
needs nginx to start. `opm enable`/`disable` never loaded the new routes.
**Root cause:** nginx resolved upstream names once, at startup. The reload
targeted a container named `nginx`; Compose names it `openhis-nginx-1`.
**Fix:** `zone` + `resolve` on every upstream (nginx 1.28), reload through
`docker compose exec`. A missing service gives 502 on its own routes only, and
a recreated service is followed to its new address.
**Tests:** `tests/unit/platform/test_env_wiring.py`

---

### DEF-037 — OpenMRS exits at startup with the current image  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `emr` profile
**Symptom:** `Error: /openmrs/data/modules is, or contains, a mount point`, then
`mv: inter-device move failed … openmrs-runtime.properties`.
**Root cause:** the `nightly` image now rebuilds `data/modules` and rewrites
`openmrs-runtime.properties` at each start; both were bind-mounted.
**Fix:** mount the `oauth2login` module in `/openmrs/distribution/openmrs_modules`
and let OpenMRS create its own runtime properties. The mounted file also gave
every site the same, public `encryption.key`.
**Also fixed:** the image moved to `authentication` 2.6.0 while only 2.2.0 was
masked. That module conflicts with `oauth2login`: every sign-in, of users and of
services, was refused (302 to the login page).
**Also fixed:** the image created 50 fictitious patients on the first boot, which
took it past the health limit (`make up` failed after 13 minutes). None are
created now, and the limit is 30 minutes.
Third-party images are pinned to the versions tested here: `nightly` and
`latest` changed under an unchanged repository, which is what broke the profile.
**Tests:** `tests/unit/platform/test_env_wiring.py`

---

### DEF-038 — OpenELIS never starts on a fresh install  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `laboratory` profile
**Symptom:** the container stays in `Created`, or waits for OIDC discovery and
then boots without SSO.
**Root cause:** it waited for `oe-fhir-store` to be healthy, but the HAPI image
has no shell or `wget` to run the probe. It also reached nginx through the
Docker host, which a host firewall (ufw) blocks.
**Fix:** wait for `service_started` and remove the probe; nginx has a fixed
address on `openhis-net` that OpenELIS uses directly.
**Tests:** `tests/unit/platform/test_env_wiring.py`

---

### DEF-039 — Services started before Redis never receive events  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** every subscriber of the event bus (`hl7` and `integration-hub` seen live)
**Symptom:** after a first `make up`, a patient registered in the MPI never
reaches OpenELIS, until the service is restarted. Nothing in the logs.
**Root cause:** the SDK consumer created its group once, before its retry loop;
one failed connection ended the task. The same happened after a flush or a
restore of Redis.
**Fix:** the group is created again inside the retried loop.
**Also fixed:** `analytics` had no `REDIS_URL` and counted no event; Redis could
evict the whole event stream when its memory was full (`allkeys-lru`), it now
refuses writes instead (`noeviction`).
**Known gap:** `ai-controller` had no `REDIS_URL` until DEF-041.
**Tests:** `tests/unit/sdk/test_bus.py`, `tests/unit/platform/test_bus_wiring.py`,
e2e S1.6 and S1.7

---

### DEF-048 — OpenELIS keeps the public admin password, and refuses the hub  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `laboratory` profile set up with `opm init`
**Symptom:** patients registered in the MPI never reach OpenELIS (401), while
`admin` / `adminADMIN!` opens OpenELIS on every site.
**Root cause:** `OPENELIS_PASSWORD` was passed as `DEFAULT_PW`, which the image ignores.
Hidden until now by DEF-030.
**Fix:** one-shot `openelis-init` replaces the password, only while it is still
the public one.
**Tests:** `tests/unit/platform/test_env_wiring.py`, e2e S1.6

---

### DEF-033 — Every site has the same realm administrator password  *(FIXED 2026-12-25 — validated on a real Keycloak 24)*

**Affected:** `infra/keycloak/openhis-realm.json.j2`
**Symptom:** user `admin` / password `admin` logs in to the `openhis` realm with
every role, on every deployment, whatever `.env` says. The template also created
a second, personal administrator account.
**Root cause:** the realm was exported from a development instance with its users
and password hashes. `ADMIN_PASS` was generated by `opm init` but never used.
**Fix:** the password comes from `ADMIN_PASS`; the personal account is removed.
**Existing sites:** Keycloak imports the realm at first boot only. Change the
`admin` password and delete the extra account in the Keycloak console. The old
hashes stay in the public git history: do not reuse those passwords anywhere.
**Tests:** `tests/unit/platform/test_render_infra.py`

---

### DEF-034 — The admin client redirects to any address  *(FIXED 2026-12-25 — validated on a real Keycloak 24)*

**Affected:** Keycloak client `openhis-admin-spa`
**Symptom:** a crafted login link sends the authorisation code of an
administrator to a third-party site.
**Root cause:** `redirectUris: ["*"]`.
**Fix:** `http://localhost/*` only.
**Existing sites:** delete this client, nothing uses it since DEF-070. The command is there.
**Tests:** `tests/unit/platform/test_render_infra.py`

---

### DEF-035 — User management always fails from the admin dashboard  *(FIXED 2026-12-25 — validated on a real Keycloak 24)*

**Affected:** `/admin/api/identity/*`
**Symptom:** creating, changing or disabling a user fails; Keycloak
refuses the call with 403.
**Root cause:** the service account of `openhis-platform` had no
`realm-management` role.
**Fix:** it gets `manage-users`, `view-users` and `view-realm`, nothing else (it
cannot read client secrets). `manage-users` lets it reset any user's password:
`KEYCLOAK_CLIENT_SECRET` must be protected like an administrator password.
**Existing sites:** add the three roles in the Keycloak console.
**Tests:** `tests/unit/platform/test_render_infra.py`

---

### DEF-036 — Deactivating one user archives every Odoo user  *(FIXED 2026-12-25 — unit tests)*

**Affected:** `services/admin/provisioning.py`
**Symptom:** the Odoo search had no filter on the user, so all the accounts it
returned were archived. Hidden until now by DEF-035.
**Root cause:** the search domain did not include the login.
**Fix:** search on the login, read from Keycloak; nothing is archived when the
login is unknown.
**Tests:** `tests/unit/admin/test_admin_deprovision.py`

---

### DEF-013 — Patient portal: every `/api/me` call is 401 right after a successful login  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/patient-portal/`
**Symptom:** `POST /api/auth/login` answers 200 with a session token, then
`GET /api/me` with that token answers 401 `Invalid token: Not enough segments`.
No patient can use the portal.
**Root cause:** the analytics profile sets `KEYCLOAK_URL`, which activates the
SDK `JWTMiddleware` on `/api/me`. The portal's session token is an opaque id,
not a Keycloak JWT. The unit suite runs with `DEV_MODE=true`, where the
middleware does nothing.
**Fix:** `/api/me` is exempt from the middleware (`main.py`) and its router
requires the portal session for every route (`routers/me.py`). All other routes
keep JWT protection.

| Route | Protection |
|---|---|
| `/api/me`, `/api/me/*` (10 routes) | portal session (router dependency); a platform JWT is refused |
| `GET /api/auth/validate` | public in the middleware, answers 401 without a valid session |
| `POST /api/auth/login`, `POST /api/auth/logout` | public by design |
| `/`, `/api/health`, `/docs`, `/redoc`, `/openapi.json`, `/metrics` | public, unchanged (nginx blocks `/metrics`) |
| `/static/*`, every other path | JWT, unchanged |

The portal has no staff route.
**Tests:** `tests/auth/test_patient_portal_session.py`, with real JWT validation:
login to logout across every `/api/me` route, refusal of a platform JWT, and the
exact list of public routes.

---

### DEF-014 — Patient portal: unlimited sign-in attempts on MRN + birth date  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/patient-portal/`
**Symptom:** 50 wrong birth dates in a row for one MRN give 50 times 401. The
birth date is the only secret, so it can be enumerated.
**Root cause:** no attempt limit in `routers/auth.py`.
**Fix:** failures are counted per MRN in the portal's SQLite database
(`login_failures`). After 5 wrong answers the MRN is blocked for 15 minutes, then
twice as long after each further wrong answer, up to 24 hours; failures are
forgotten 24 hours after the block ends. A guesser gets about 7 dates a day. A
blocked sign-in answers 429 with `Retry-After`, identical whether or not the MRN
exists and whether or not the answer was right.

- *Bypass:* no header or address is used. The MRN must match one of the
  patient's identifiers as typed, because a FHIR search also finds `MRN-001,x`,
  and each such form would have had its own count.
- *Outage:* an OpenMRS answer other than 200 is a 503 and costs no attempt. It
  used to be reported as "Invalid credentials".
- *What an attacker can lock out:* the sign-in of an MRN they know, one MRN at a
  time. Open sessions keep working. Nothing they do blocks other patients.
- *Not covered:* a few guesses on each of many MRNs. A limit per address would
  lock out everyone behind the same proxy or hospital network.

**Tests:** `tests/unit/patient-portal/test_login_limit.py`; e2e S9.10.

---

### DEF-015 — Patient portal: an upstream failure is shown as an empty record  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/patient-portal/`
**Symptom:** when OpenMRS, OpenELIS or the RIS fails, `/api/me/allergies`,
`/diagnoses`, `/appointments`, `/results` and `/imaging` answer 200 with `[]`, and
the page says "No allergies recorded".
**Root cause:** `_fhir_get` returned `{}` and `proxy.get` returned `None` on any
error, and callers read both as "nothing on record".
**Fix:** a failed read is a 503. In `/api/me/summary` the counter of the failed
source is `null` and the others are still served. A RIS 404 on a report still
means "no report yet". The page says "Could not load your allergies. This does
not mean there are none" in the section concerned.
**Tests:** `tests/unit/patient-portal/test_upstream_failures.py`. The page itself
has no automated test; it was checked by hand in a browser with fake upstreams.
**Consequence to expect:** reads that never worked in the deployed stack now show
as unavailable instead of empty.

---

### DEF-018 — HL7 inbound: messages acknowledged but not stored, results lost  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/hl7/`
**Files:** `handlers.py`, `parser.py`, `builder.py`, `routers/messages.py`
**Symptom:** a message received over MLLP was answered `AA` and left no row in
`messages`. A failed call to OpenMRS or Redis was logged and still answered
`AA`. An ORU^R01 carrying a potassium of 7.9 was acknowledged and its value was
transmitted nowhere. `POST /api/messages/inbound` answered `AA` before
handling the message.
**Impact:** a sender drops a message once it reads `AA`, so the data was gone.
**Root cause:** `dispatch` never wrote to the database; every helper caught its
exceptions and returned `None`; `handle_oru_r01` posted a DiagnosticReport
with status `final` and no observation. `ADT^A01^ADT_A01`, the usual v2.5
spelling, matched no handler and was acknowledged without being handled.
**Fix:**
- MLLP and HTTP share `receive()`: store, handle, then acknowledge. `AA` =
  stored and handled; `AE` = stored, handling failed; `AR` = stored, refused
  (unsupported type, no PID-3, several patients or messages in one). The reason
  is in `error_msg`. Text that is not HL7 keeps its `AE`.
- ORU^R01 publishes the new event `observation.received` with every OBX (code,
  value, unit, reference range, abnormal flag, status) grouped by OBR. It
  replaces the direct write to OpenMRS, which broke the adapter rule.
  `lab_result.ready` was not reused: it points to an OpenELIS report, and hl7
  itself turns it into an outbound ORU.
- A message sent again (same MSH-10, same content except MSH-7) keeps its row:
  acknowledged only if already handled, handled again otherwise.
- A failed patient search no longer creates a patient; birth dates are sent to
  FHIR as `YYYY-MM-DD`.

**Results reach a patient record since DEF-044.** The hub's consumer group
acknowledged event types it did not know: results received between the two fixes
must be replayed from the hl7 `messages` table.
**Also needed for ADT:** OpenMRS only accepts a service account that has a
matching user, and `infra/openmrs/init/10-service-accounts.sql` creates one for
the hub only (see DEF-011). Until `service-account-hl7-sa` exists, ADT messages
are expected to be answered `AE`. They were lost silently before.
**Tests:** `tests/unit/hl7/test_inbound_ack.py`, through the real MLLP server
and the HTTP route. Five existing tests expected `AA` while OpenMRS or Redis
did not answer; they now run with a working one.

---

### DEF-019 — HL7 inbound: accented names corrupted, messages lost by the framing  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/hl7/`
**Files:** `mllp.py`, `builder.py`
**Symptom:** `BENAÏSSA^Zoé` sent in Latin-1 was stored as `BENA�SSA^Zo�` and
acknowledged. Two framing faults were found while checking: a message that
followed another without the CR after FS was lost without an ACK, and an
interrupted message was glued to the next one.
**Root cause:** content was always decoded as UTF-8 with
`errors="replace"`, whatever MSH-18 said. The read loop skipped two bytes after
FS without looking at them, and started a message at the first VT, not the last.
**Fix:** MSH-18 decides (UTF-8, 8859/1 to 8859/9, 8859/15, Windows-1252).
When it is empty or `ASCII`: UTF-8, then Windows-1252. Content that contradicts
MSH-18, or an unsupported character set, is stored and refused with `AR`
instead of being guessed. The ACK uses the encoding of the message and repeats
its MSH-18.
**Tests:** `tests/unit/hl7/test_mllp_charset.py`.

---

### DEF-020 — HL7 HTTP API open to anyone  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/hl7/`, `compose/base.yml`
**Symptom:** `/hl7/api/*`, patient messages included, answered 200 without a
token.
**Root cause:** same as DEF-007: `KEYCLOAK_URL` was missing from the container.
Here the SDK `JWTMiddleware` lets every request through when it is absent.
`tests/auth` did not see it because the harness sets the variable itself.
**Fix:** `KEYCLOAK_URL` and `KEYCLOAK_REALM` set in compose; `KEYCLOAK_URL`
required by the manifest and by the startup guard. The web page now sends the
token of the portal session.
**Remaining:** any valid token was accepted, whatever its role, until DEF-088.
**Tests:** `tests/unit/hl7/test_main.py::TestEnvGuard`, which also checks that
compose provides every required variable; e2e S7.8.

---

### DEF-021 — ADT^A40 merges lost  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected services:** `services/hl7/`, `services/mpi/`
**Symptom:** an ADT^A40 was answered `AA` and no patient was merged.
**Root cause:** the handler called `POST /api/crossref/merge`, which the MPI
does not have (405), without a token, and ignored the answer.
**Decision of the repository owner (2026-12-26):** a message never merges patients.
Joining the records of two people by mistake cannot be undone, so a person decides.
**Fix:**
- *HL7.* The gateway sends the two MRNs to `POST /api/matching/requests`. PID-3 is the
  patient to keep, MRG-1 the other one. It answers `AA` "Sent for review, not merged
  yet", or `AE` when the MPI is unreachable or does not know both patients. It no
  longer touches OpenMRS.
- *MPI.* The pair goes first in the review queue, with the application that asks, the
  record it wants to keep and the score of the matcher. A pair that was marked as
  different goes back to the queue, and the audit log keeps the earlier decision.
  Only an administrator can confirm, as for any other pair (DEF-022).
- *Bus.* `patient.merged` is published by the MPI, for every merge, once it is done.

**Limit:** a merge in the MPI does not merge the two charts of OpenMRS. The
administrator does it there too ("Find Patients to Merge" of the legacy administration).
**Tests:** `tests/unit/hl7/test_a40_merge.py`, `tests/unit/mpi/test_matching.py`
(section DEF-021), e2e S7.11

---

### DEF-022 — Confirming a duplicate does not merge it, and the reviewer is whatever the caller types  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/mpi/`
**Files:** `routers/matching.py`, `routers/patients.py`, `static/index.html`
**Symptom:** `POST /api/matching/candidates/{id}/resolve` with
`confirmed_match` returned 200 and removed the pair from the review queue, but
both records stayed active. `reviewed_by`, and `performed_by` on the merge
route, were copied from the request body, so the audit trail could name anyone.
**Root cause:** The route only updated the candidate's status. The docstring
("also supply surviving_id to trigger merge") and the review page (a **Merge**
button that called the resolve route, then the merge route) both describe a
merge; if the second call was cancelled or refused, the pair was lost.
**Fix:** `confirmed_match` merges the pair in the same transaction, through
`merge_records`, the function the merge route now uses too. The caller must
name the surviving record in `surviving_id` (400 otherwise). Reviewer and merge
author come from the token. Because it merges, `confirmed_match` requires the
`admin` role like the merge route; clinicians keep `confirmed_no_match`, and
the page tells them so. Both records are locked during a merge, and the retired
record's other pending pairs move to the survivor.
**Not covered:** pairs confirmed before this fix are still two active records; they can be
listed with `?status=confirmed_match` and resolved again with `surviving_id`.
**Tests:** `tests/unit/mpi/test_matching.py`, section DEF-022 (with real tokens
for the author and the roles).

---

### DEF-023 — Patient search is case-sensitive, and the exact lookup returns partial matches  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/mpi/`
**Files:** `matcher.py`, `routers/patients.py`, `routers/fhir.py`
**Symptom:** Searching `dupont` found nobody where `Dupont` found two patients;
`%` matched everyone. `GET /api/patients/lookup` with firstname `An` and
lastname `Mar` returned Anna Martin.
**Root cause:** The three routes used `LIKE '%<typed text>%'`, which is
case-sensitive and treats `%` and `_` as wildcards, including for the lookup.
**Fix:** One normalisation, `matcher.search_key` (case, accents, spaces,
hyphens, apostrophes; every other character is kept as text), applied to what
is typed and to what is stored. The search requires every typed word in the
names or the MRN, so "dupont zoe" works; the lookup requires equal names; the
FHIR façade follows FHIR string search (`family` and `given` start with the
value) and accepts `name`. FHIR searches still need a birthdate, because
`/fhir` accepts any authenticated token. The comparison runs in Python: no
PostgreSQL extension (the `mpi` role may not be allowed to create one), no
schema change, no backfill. It is linear: about 0.4 s for 100 000 patients.
**Tests:** `tests/unit/mpi/test_patients.py`, `tests/unit/mpi/test_fhir_facade.py`.

---

### DEF-024 — Names in Arabic script are erased before comparison  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/mpi/`
**File:** `matcher.py`
**Symptom:** Two patients with the same name in Arabic script and the same sex
scored 0.1; duplicates in Arabic script were never proposed.
**Root cause:** `_norm` deleted every character outside `a-z0-9`, so the name
became empty.
**Fix:** The comparison key keeps the letters and digits of any script, and
folds the Arabic spelling variants (hamza carriers, alef wasla, alef maksura,
ta marbuta, vowel marks, tatweel, Persian yeh and keheh). The phonetic floor is
limited to Latin names: Metaphone returns an empty code for Arabic, which would
have made any two Arabic names 0.85 similar. Empty names never match. There is
no transliteration between Arabic and Latin.
**Tests:** `tests/unit/mpi/test_matcher.py`, section DEF-024; 56 pairs in Arabic
script added to `tests/benchmarks` (floors unchanged, figures and known
weaknesses in [mpi-matching.md](../benchmarks/mpi-matching.md)).

---

### DEF-025 — Events for the MRN of a merged record end in the dead-letter queue  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/mpi/`
**File:** `bus_consumer.py`
**Symptom:** A `patient.registered` event carrying the MRN of a merged record
raised `UniqueViolation`; after five deliveries it was parked on
`openhis:events:dlq` and the system ID it carried was lost.
**Root cause:** The consumer looked for an active record only. A merged record
keeps its MRN, so the consumer tried to create a second record with it.
**Fix:** The consumer follows `merged_into` to the active record, through
chained merges, applies the event to it and publishes `patient.synced` with the
survivor's `master_id` and MRN. A chain that loops or leads nowhere raises an
error naming the MRN, so the event is parked with a usable reason.
**Tests:** `tests/unit/mpi/test_bus_consumer.py`, section DEF-025.

---

### DEF-040 — An incomplete AI result is shown as normal  *(FIXED 2026-12-25 — unit tests)*

**Affected:** `services/ai-controller/runner.py`
**Symptom:** a pipeline whose `result.json` has no `normal` field gets a green
"Normal" badge.
**Root cause:** `result.get("normal", True)`.
**Fix:** a missing or invalid flag is stored as `null` and shown as "Undetermined".
**Tests:** `tests/unit/ai-controller/test_runner_clinical.py`

---

### DEF-041 — AI results never reach OpenMRS  *(FIXED 2026-12-27 — validated on a local full stack)*

**Affected:** `ai-controller` → `integration-hub` → OpenMRS
**Symptom:** a completed job leaves no Observation in the patient's record.
**Root cause:** `runner.py` called the hub without a token and ignored the refusal;
`ai-controller` had no service account; its `GET /api/jobs/{id}` refused the hub's role; the
stored summary had no `findings`, so the translator produced nothing. The hub would also have
used the patient ID of the images as an OpenMRS id, without a concept, which OpenMRS refuses.
`ai-controller` had no `REDIS_URL` either, so its rules on laboratory results never ran.

It was left open on purpose: the shipped pipelines (`pipelines/poc-*`) draw their findings at
random, for demonstration.
**Fix:** a result goes to OpenMRS only if both conditions are met.
- *It is not a demonstration.* The job keeps the mark: a pipeline whose id starts with `poc-`,
  or whose image starts with `openhis/poc-`. The hub refuses any result that is not marked as real.
- *An administrator switched "To OpenMRS" on* for this pipeline, in the page of the AI
  controller. Off by default, imaging pipelines only.

The Observation is `preliminary`. Its text starts with "AI RESULT - NOT REVIEWED BY A
RADIOLOGIST" and names the pipeline, its version and the study. The patient is the one whose
number is the patient ID of the images; without one, the hub tries again, then says so in its
audit. A job waits in the database of the AI controller until the hub accepts its notice.

Rules on laboratory results now run: the pipeline gets the patient and the values from the hub,
and runs again when the laboratory corrects them. An image no longer starts these pipelines.
**To know:**
- The pages of the OpenMRS patient chart do not show the text of these observations (summary,
  results, visits, orders and attachments checked). It is in the record and in the FHIR API
  (`Observation?patient=…&code=<concept>`). Clinicians read it once the site adds a page or a
  form that shows the concept "Radiology results" (CIEL 1392).
- The patient ID of the images must be the number of the patient at the hospital.
- The two seeded clinical demonstrations (`poc-lab-risk`, `poc-emr-alert`) have no image in this
  repository. Their rules are off.

**Existing sites:** Keycloak imports the realm at first boot only. Until the new client exists,
the AI pages work as before and the notices wait. To add it:

```bash
echo "AI_CONTROLLER_KC_CLIENT_SECRET=$(openssl rand -hex 32)" >> .env
opm render-infra
KC="docker compose -f compose/base.yml exec keycloak /opt/keycloak/bin/kcadm.sh"
$KC config credentials --server http://localhost:8080/keycloak --realm master --user <KEYCLOAK_ADMIN>
python3 -c "import json; print(json.dumps(next(c for c in json.load(open(
  'infra/keycloak/openhis-realm.json'))['clients'] if c['clientId'] == 'ai-controller-sa')))" |
  docker compose -f compose/base.yml exec -T keycloak /opt/keycloak/bin/kcadm.sh create clients -r openhis -f -
$KC add-roles -r openhis --uusername service-account-ai-controller-sa --rolename internal-sync
make up
```

**Tests:** `tests/unit/ai-controller/test_hub.py`, `tests/unit/integration-hub/test_ai_results.py`,
`tests/unit/platform/test_bus_wiring.py` and `test_render_infra.py`; e2e S3.11 and S3.12.

---

### DEF-042 — OpenMRS refuses the patient portal, the HL7 gateway and the RIS  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `infra/openmrs/init/10-service-accounts.sql`
**Symptom:** no patient can sign in to the portal, and OpenMRS answers every call
of the HL7 gateway and the RIS with a 302 to its login page.
**Root cause:** OpenMRS accepts a service token only if a user named
`service-account-<client>` exists. Only `integration-hub-sa` had one (DEF-011).
**Fix:** `openmrs-init` creates `patient-portal-sa` and `hl7-sa`, without a password,
each with a role holding only the privileges its FHIR calls need. The RIS no longer
calls OpenMRS (DEF-051).

---

### DEF-051 — Imaging orders placed in OpenMRS never reach the RIS  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `services/ris/`, `services/integration-hub/`,
`compose/profiles/imaging.yml`, `infra/openmrs/init/10-service-accounts.sql`
**Symptom:** an imaging order placed in OpenMRS never appears in the RIS worklist.
The RIS logs `OpenMRS FHIR query failed` every minute.
**Root cause:** the query filters on `ServiceRequest?category=363679005`. OpenMRS
answers 400: it supports neither `category` nor `status` on ServiceRequest.
**Fix:**
- The hub reads the orders (DEF-052). Those that OpenMRS classes as
  `Radiology/Imaging Procedure` are published as `imaging_order.routed`, after
  checking that the order is still active.
- The RIS takes them from the bus. `openmrs_order_id` is unique, so an event
  delivered twice makes one order.
- OpenMRS knows neither the modality, the body part nor the accession number: they
  stay empty. The worklist shows the name of the exam (new column `exam`) and the
  report form what the clinician wrote.
- The RIS no longer calls OpenMRS: `openmrs_sync.py`, `OPENMRS_URL` and the
  OpenMRS account of `ris-sa` are removed. `REDIS_URL` is required at start-up.

**Existing sites:** the user `service-account-ris-sa` stays in an OpenMRS database
that is already initialised. Nothing uses it any more; retire it by hand.

**Limits:**
- An order stopped in OpenMRS after it was sent stays PENDING in the RIS. An order
  revised in OpenMRS is a new one there, so the exam is then listed twice.
- The page of the RIS has no field to fill in the modality or the body part of an
  existing order, and its API none for the accession number.

**Tests:** `tests/unit/ris/test_bus_consumer.py`,
`tests/unit/integration-hub/test_order_routing.py`,
`tests/unit/platform/test_bus_wiring.py`; e2e S3.8.

---

### DEF-052 — No laboratory order of OpenMRS reaches OpenELIS  *(FIXED 2026-12-25 — validated on a local full stack; imported by OpenELIS since DEF-060)*

**Affected:** `services/integration-hub/app/worker.py`,
`app/services/openmrs.py`, `app/services/openelis.py`
**Symptom:** a laboratory order placed in OpenMRS goes nowhere. The hub audits
`poll_error` for the orders.
**Root cause:** the hub asked for `ServiceRequest?status=active`, which OpenMRS
refuses with 400. Had it answered, every order, imaging included, would have been
sent to `/OpenELIS-Global/fhir/ServiceRequest`, which OpenELIS does not serve (404).
**Fix:**
- The hub reads the orders by date (`_lastUpdated`), all pages. The time of the
  latest order is kept in Redis (`hub:cursor:orders`), and each cycle starts 10
  minutes before it. The first cycle looks back 7 days.
- The class of the ordered concept, read through the REST API, gives the
  department: `Test` and `LabSet` for the laboratory, `Radiology/Imaging Procedure`
  for the RIS (DEF-051). An order of any other class is not sent, and audited once
  as `order_not_routed`.
- A laboratory order without a LOINC code is not sent either, and audited the same
  way: OpenELIS knows its tests by that code, and OpenMRS also classes as `Test`
  what no laboratory does, such as an ECG.
- The order goes to the FHIR store of OpenELIS, under its OpenMRS id (sending it
  twice makes one order) and for the OpenELIS patient linked to the OpenMRS one. A
  patient not linked yet is sent first, and the order follows at the next attempt.
  An order that is no longer active is not sent.

**Then:** DEF-060 makes OpenELIS import these orders.

**Other limits:**
- Many tests of the shipped OpenMRS dictionary have no LOINC code, serum potassium
  and serum electrolytes among them. Their orders are refused until the site maps
  them.
- An order stopped in OpenMRS after it was sent stays active in OpenELIS.
- Orders of a module that is not deployed are skipped. When it is enabled later,
  only those of the last 10 minutes before the latest order are sent.

**Tests:** `tests/unit/integration-hub/test_order_routing.py`; e2e S2.5, which was
an `xfail`.

---

### DEF-054 — A laboratory result is filed under nobody in OpenMRS  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `services/integration-hub/app/worker.py`, `app/services/openelis.py`
**Symptom:** the audit log says that a result of OpenELIS was sent to OpenMRS, and
the patient's record does not have it.
**Root cause:** the report was sent as it came, with the patient id of OpenELIS.
OpenMRS answers 201 to a report about a patient it does not have, and files it
without a patient.
**Fix:** the hub finds the OpenMRS patient through the link it writes in OpenELIS
("ST Number", DEF-043). It checks that this link leads back to the same OpenELIS
patient, and that OpenMRS has the patient. No link, several, a link shared by two
records or an inactive record is a failure: audited as `result_route_failed` and
retried, never guessed.
**To know:**
- Results of patients whom the laboratory entered by hand are now failures. They
  used to be audited "ok" and lost.
- Reports already filed without a patient stay so in OpenMRS.
- `lab_result.ready` still carries the ids of OpenELIS, `subject` included: its
  subscribers read the report back there.
- The report has the name and status of the test. Its value is an Observation: DEF-085.
- The reports of this validation were made by hand. OpenMRS refused the real ones:
  DEF-084.
- OpenMRS refuses (422) a report whose code is not in its dictionary.

**Tests:** `tests/unit/integration-hub/test_result_routing.py`; e2e S2.6, now
seeded with the patient id of OpenELIS.

---

### DEF-055 — Patients registered in OpenMRS never reach the MPI  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `services/integration-hub/app/worker.py`,
`app/services/__init__.py`, `app/services/odoo.py`, `app/services/openelis.py`
**Symptom:** a patient registered in OpenMRS is not in the MPI, and an HL7 A40 merge
does not find it.
**Root cause:** the hub looked for an identifier with type code `MR`, `MRN` or none.
OpenMRS gives the uuid of the type instead, so `patient.registered` carried an empty
MRN, and the MPI skips those. The Odoo and OpenELIS adapters took the first
identifier, whichever it was.
**Fix:** one function for all (`mrn_identifier`): the "Legacy ID", which holds the
MRN of the hospital for a patient registered from HL7, otherwise the preferred
identifier (the "OpenMRS ID").
**Existing sites:** the patients already announced without an MRN are not announced
again. Delete the Redis keys `hub:dedup:patients` and `hub:dedup:patients-mpi` once.
The poll reads the latest 100 patients; an older one is announced when it is next
modified in OpenMRS.
**Limit:** a patient who gets a Legacy ID after being announced keeps the first MRN
in the MPI.
**Tests:** `tests/unit/integration-hub/test_patient_mrn.py`; e2e S1.8.

---

### DEF-045 — Keycloak loses its users when its container is recreated  *(FIXED 2026-12-25 — validated on a real Keycloak 24)*

**Affected:** `compose/base.yml`
**Symptom:** users created on site, changed passwords and realm settings
disappear after an image update or a configuration change.
**Root cause:** no volume: the database was inside the container.
**Fix:** `keycloak-data` volume, included in `make backup`.
**Upgrade:** the first start creates an empty volume and imports the realm again.
To keep existing users, first run `make backup ARGS="--keycloak-export"`, then
import that export.
**Tests:** `tests/unit/platform/test_keycloak_compose.py`, `test_backup_scripts.py`

---

### DEF-046 — Keycloak does not start with the production override  *(FIXED 2026-12-25 — validated on a real Keycloak 24)*

**Affected:** `compose/overrides/production.yml`
**Symptom:** the container exits: `You can not set both 'hostname' and 'hostname-url' options`.
**Root cause:** `KC_HOSTNAME` conflicts with the base file. `--optimized` also
needs an image built beforehand, the realm was not imported, and with http
disabled no service could have reached Keycloak.
**Fix:** `KC_HOSTNAME_URL=https://$KEYCLOAK_HOSTNAME/keycloak`, `start
--import-realm`, http kept inside the Docker network.
**Tests:** `tests/unit/platform/test_keycloak_compose.py`

---

### DEF-047 — Sign-in only works from a browser on the server itself  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** every deployment used from another computer, or under a host name
**Symptom:** the login page redirects to `http://localhost/…`, which is the user's
own computer.
**Root cause:** `http://localhost` was hardcoded as the public address in Compose, in
the Keycloak realm and in the sign-in settings of OpenMRS, OpenELIS and Odoo.
**Fix:** one public address, `OPENHIS_PUBLIC_URL`, that every file follows.
- `opm init` asks for it. `opm set-address <address>` changes it later and leaves the
  passwords and secrets alone.
- It is `http://localhost` or `https://<name or IPv4 address>`. Other `http://`
  addresses are refused: browsers disable there the cryptography that the sign-in of
  the admin, MPI and RIS pages needs.
- nginx serves HTTPS itself with `infra/ssl/tls.crt` and `tls.key`, self-signed if the
  site has none. Requests for any other address are sent to the public one, except
  `http://localhost`, which keeps working on the server.
- The realm holds no address any more. Its return addresses are relative, and Keycloak
  completes them with the public address and refuses the others.
- OpenELIS reads the settings of Keycloak inside the Docker network
  (`infra/openelis/ClientRegistrations.java`), so it no longer needs nginx, or a trusted
  certificate, to start.
- OpenMRS takes the scheme from nginx (`OMRS_TRUSTED_PROXIES`). Without it, it asked
  Keycloak to come back on `http://`.

**Existing sites** that stay on `http://localhost` have nothing to do. The others tell
Keycloak once, because it imports the realm at first boot only:

```bash
KC="docker compose -f compose/base.yml exec keycloak /opt/keycloak/bin/kcadm.sh"
$KC config credentials --server http://localhost:8080/keycloak --realm master --user <KEYCLOAK_ADMIN>
while read -r id path; do
  $KC update "clients/$id" -r openhis -s "redirectUris=[\"$path\"]" -s 'webOrigins=["+"]' < /dev/null
done <<'END'
0ba53a06-2360-48ad-a6ae-9d9bc2b54f65 /*
3037a821-dab9-43d8-a49c-07b274fefd2e /*
83131522-0bcf-4ff3-b870-8e7cb5588420 /openmrs/*
5eeacc24-5194-407e-a73e-079e78e44b62 /OpenELIS-Global/*
END
opm set-address https://his.example.org
make up
```

`KEYCLOAK_PUBLIC_URL` and `KEYCLOAK_HOSTNAME` are no longer read from `.env`. A site that uses
`compose/overrides/production.yml` must set `OPENHIS_PUBLIC_URL` instead.

**Validated with:** a browser that cannot reach `localhost`, signing in to the portal,
admin, MPI, RIS, OpenMRS, OpenELIS, Odoo and Orthanc on an IP address and on a host name;
then the whole e2e suite.
**Limits:** no port and no IPv6 address in the public address. Ports 8082 (OpenELIS) and
8069 (Odoo) are still published without HTTPS: close them in the firewall.
**Tests:** `tests/unit/platform/test_public_address.py`, e2e S4.11 to S4.14

---

### DEF-044 — HL7 results never reach OpenMRS; radiology reports carry no concept  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/integration-hub/`
**Files:** `app/hl7_results.py`, `app/translators/observation.py`,
`app/db/retry_queue.py`, `app/routers/events.py`,
`app/translators/diagnostic_report.py`, `app/services/openmrs.py`
**Symptom:** an ORU^R01 was stored and answered `AA`, and its values stopped at
the bus. OpenMRS refused every radiology report (422).
**Root cause:** no service consumed `observation.received`. Radiology reports had
a `code.text` only, and fhir2 needs a concept of the OpenMRS dictionary.
**Fix, results:**
- The hub stores all the results of a message in its durable queue, in one
  transaction, before the bus entry is acknowledged. A repeated event (same
  `message_id`, same content) adds nothing. Each result is then delivered,
  audited and retried alone, at the next poll cycle.
- One Observation per OBX, under the one OpenMRS patient holding the MRN. NM and
  plain SN numbers are quantities; every other value stays text.
- OBX-11: F `final`; P, R and S `preliminary`; C `amended`, because OpenMRS stores
  `corrected` as `final`. Anything else (D, W, X, I…) is refused: OpenMRS would
  store it as `final` too.
- OpenMRS drops the unit it receives and displays the one of its concept, so
  79 g/L would read 79 g/dL. The hub reads the concept first (REST API) and
  refuses another unit, a wrong datatype, an unknown code, an ambiguous one, or one
  mapped only to a more specific concept (`NARROWER-THAN`).
  Only the spelling may differ (l/L, `10*3`/`10^3`, µ/u).
**Fix, radiology:** the report carries the CIEL concept "Radiology results"
(1392). fhir2 4.3.0 ignores `presentedForm`, so an impression over 1024 characters
is filed whole as a linked Observation, replaced after an addendum, and the
conclusion starts with `[SHORTENED - …]`.
**Limits of OpenMRS to know about:**
- For a numeric result it computes the flag again from the ranges of its own
  concept, and shows those ranges: the flag and the reference range of the
  laboratory are sent but not kept.
- Qualitative results are refused by the "Coded" concepts, and "<10" by the
  numeric ones, because both are sent as text.
- Some units of the shipped dictionary differ from those laboratories use:
  platelets in `10^3/mL`, ALT in `IU/L`, phosphate in `g/dL`. These results are
  refused until the site corrects its dictionary or the analyser setting.
- The shipped dictionary maps only some of the usual LOINC codes: haemoglobin and
  creatinine, for example, but not potassium (2823-3). The others are refused until
  the site maps them.
- A correction or a withdrawal does not touch the Observation filed earlier: it
  must be voided in OpenMRS.
- The findings of a radiology report are only in `presentedForm`: OpenMRS does not
  show them.
**Dates:** OBX-14, else OBR-7; without either the result is refused. A time
without an offset is read in the time zone of the hub container (UTC unless `TZ`
is set).
**Tests:** `tests/unit/integration-hub/test_hl7_results.py`,
`test_report_final.py`; e2e S7.9.

---

### DEF-043 — Patient portal: lab results and imaging can never be shown  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected services:** `services/patient-portal/`, `services/integration-hub/`,
`services/ris/`
**Observed on:** 2026-12-25, code audit.
**Symptom:** on a real stack the "Lab Results" and "Imaging" tabs always say
that the records could not be loaded. Had the RIS answered, a report would have
disappeared from the portal the day it was corrected.
**Root cause:**
- the portal called the RIS directly and without a token (401). It asked for the
  orders of all patients and filtered them itself;
- it asked OpenELIS for `/fhir/R4/DiagnosticReport`: the path is wrong, and
  OpenELIS does not serve that resource. Results are in its FHIR store;
- it only showed reports in status `FINAL`, not `ADDENDUM`;
- nothing linked a patient of OpenELIS to one of OpenMRS. OpenELIS gives each
  patient its own id and drops the identifiers it does not know. OpenMRS sends
  identifiers without a `system`: OpenELIS then answers 201 with an empty body
  and creates nothing. The hub took this for a success, so no patient polled
  from OpenMRS reached the laboratory although the audit log said "ok".

**Fix:**
- *Link.* The hub stores the OpenMRS patient id in the "ST Number" of the
  OpenELIS patient, and searches it before creating one. A record already linked
  is not overwritten. A 201 without an id is a failure: audited, then retried.
- *Reads.* `GET /api/context/patients/{openmrs_id}/lab-reports` and `/imaging`,
  on the hub, return one patient's data, reduced to what the portal shows. Each
  read writes an audit row naming the caller. 503 means that a system could not
  be read. 409 means that the patient is not known for certain there: no linked
  record, several, or an inactive one; an MRN shared by two patients; an answer
  holding the record of somebody else. The portal turns both into its 503.
- *RIS.* `GET /api/orders` takes an exact `mrn` filter, and accepts the hub's
  `internal-sync` role with this filter only.
- *Portal.* It calls the hub with its own token. The page says when a report was
  corrected and shows the addenda. `INTEGRATION_HUB_URL` replaces `RIS_URL` and
  `OPENELIS_URL`.

**Role:** `service-account-patient-portal-sa` gets a new realm role,
`patient-context`, which opens these two reads and nothing else. Keycloak
imports the realm at first boot only, so existing sites must create the role and
give it to that account, in the Keycloak console or with:

```bash
KC="docker compose -f compose/base.yml exec keycloak /opt/keycloak/bin/kcadm.sh"
$KC config credentials --server http://localhost:8080/keycloak --realm master --user <KEYCLOAK_ADMIN>
$KC create roles -r openhis -s name=patient-context
$KC add-roles -r openhis --uusername service-account-patient-portal-sa --rolename patient-context
```

Until then the hub answers 403 and both tabs keep saying "could not load".

**Existing patients:** those polled before this fix are marked as delivered and
are not sent again: their lab tab says "could not load". Delete the Redis key
`hub:dedup:patients` to have the hub send them. The poll reads the latest 100
patients; an older one is sent when it is next modified in OpenMRS.

**Limits:**
- A patient whom the laboratory entered by hand gets a second OpenELIS record,
  made by the hub, and the portal shows the results of that one only: earlier
  results are missing from the list without a warning. OpenELIS can merge two
  records, but leaves the reports already in its FHIR store under the old one.
- OpenELIS refused names with letters that French does not have: see DEF-128.
- OpenELIS writes neither a conclusion nor the values in its report: the tab
  shows the name, date and status of each test.
- Results written before DEF-053 was fixed are lost for the lab tab if the FHIR
  store has restarted since.

**Tests:** `tests/unit/integration-hub/test_openelis_patient_link.py`,
`test_patient_context.py`, `test_hub_auth_gates.py::TestPatientContextGates`,
`tests/unit/ris/test_orders.py` and `test_auth_roles.py` (DEF-043 sections),
`tests/unit/patient-portal/test_main.py` and `test_upstream_failures.py`,
`tests/unit/platform/test_render_infra.py` and `test_env_wiring.py`; e2e S9.11.

---

### DEF-049 — Analytics shows 0 for every number it cannot read  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected services:** `services/analytics/`, with a new count route in
`services/integration-hub/`, `services/ris/` and `services/ai-controller/`
**Observed on:** 2026-12-25, live stack.
**Symptom:** the collector stores 0 patients, 0 lab tests and 0 imaging orders,
whatever the site holds. The page itself shows "Failed to load metrics: 401",
even to somebody signed in.
**Root cause:**
- *OpenMRS:* refuses `analytics-sa`, which has no OpenMRS user. It also has no
  `status` filter on Encounter and ServiceRequest (400).
- *OpenELIS:* `/fhir/R4/DiagnosticReport` does not exist (302 to the login page).
- *RIS and ai-controller:* no token was sent, and `analytics-sa` had no role.
- *Collector:* every failure became 0 and was logged at DEBUG only.
- *Page:* called its API, and the two CSV exports, without a token.
- *AI job duration:* `runner.py` computed it before it stored the end time, so it
  was always empty.

**Fix:**
- *Hub:* `GET /api/context/counts` (`platform-counts`, audited) returns counts only.
  `null`: the source could not be read. Missing: module not in `OPENHIS_PROFILES`.
- *RIS and ai-controller:* `GET /api/orders/counts` and `GET /api/jobs/stats` return
  numbers only. The lists, which hold patient names, stay closed to analytics.
- *Role:* `service-account-analytics-sa` gets a new role, `platform-counts`, which
  opens these three routes and nothing else.
- *Collector:* one failed source gives `null` for its own metrics and a WARNING.
  Trends skip `null`.
- *AI job duration:* computed once the end time is stored.
- *Page:* sends the portal's token, also for the CSV exports (role `admin`). "Unavailable": source not read. "—": no value.

| Number on the page | Now means |
|---|---|
| OpenMRS Patients (was "Master Patients") | patients in OpenMRS, not MPI master records |
| Updated today (was "new today") | patients created or changed today; OpenMRS cannot tell them apart |
| Active Visits (was "Active Encounters") | visits not ended; an OpenMRS encounter is neither open nor closed |
| Lab Pending / Completed | tests requested in OpenELIS without a validated result / with one |
| Imaging Pending | cancelled orders are no longer counted |
| AI Success Rate | finished jobs only; no value while none is finished |

**Upgrade:** Keycloak imports the realm at first boot only. On an existing site,
create the realm role `platform-counts` and give it to `service-account-analytics-sa`.
Zeros stored before this fix stay in the history (90 days) and in the CSV exports.
**Remaining:**
- AI jobs finished before this fix keep no duration; "Avg Duration" ignores them.
- Nothing collects the Billing, MPI and turnaround numbers of the page.

**Tests:** `tests/unit/integration-hub/test_context_counts.py`,
`tests/unit/analytics/test_collector.py`, `test_auth_roles.py` and `test_orders.py`
(RIS), `test_pipelines_auth.py`, `test_jobs.py` and `test_runner_clinical.py`
(ai-controller), `test_render_infra.py`; e2e S8.7.

---

### DEF-053 — A restart erases the laboratory results the platform reads  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `compose/profiles/laboratory.yml`
**Symptom:** after a restart of the server, the patient portal shows no laboratory
result, the dashboard counts none, and results the hub had not read yet never reach
OpenMRS.
**Root cause:** `oe-fhir-store` kept its data in memory (H2). OpenELIS writes each
result there once and does not write it again.
**Fix:** the store uses the `hapi_fhir` database of the shared Postgres, which
already existed, unused, and which `make backup` already covers. H2 in a file was
tried and rejected: a hard stop lost the last writes.
**Upgrade:** the store starts empty, as after any restart before this fix.
**Tests:** `tests/unit/platform/test_env_wiring.py::test_openelis_results_survive_a_restart`

---

### DEF-056 — The AI and simulator pages answer 401 to everybody  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `services/ai-controller/static/index.html`, `services/simulator/static/index.html`
**Symptom:** both pages open but stay empty, also for a signed-in administrator.
**Root cause:** their API requires a token since T-06, and the pages send none.
**Fix:** they send the portal's token, downloads included. Since the AI page now
shows results, it warns that the shipped `poc-*` pipelines draw their findings at
random, and `saveback_artifact` refuses to save those to the PACS.
**Left alone on purpose:** `infra/ohif/ai-panel.html` sends no token either. It links
a result to any order of the same modality when it finds no better match, so to
another patient: that must be fixed before the page is given access.
**Tests:** `tests/unit/platform/test_env_wiring.py::test_staff_pages_send_the_portal_token`,
`tests/unit/ai-controller/test_runner_clinical.py`

---

### DEF-050 — HL7 admissions, updates and discharges do nothing in OpenMRS  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/hl7/`
**Files:** `handlers.py`, `infra/openmrs/init/10-service-accounts.sql`
**Symptom:** a hospital that sends its admissions by HL7 gets an empty OpenMRS.
A04 for an unknown patient: `AE` (422). A01 for a known one: `AE` (400), no visit.
A08 and A03: `AA`, and nothing changes.
**Root cause:** the patient was sent without the "OpenMRS ID" that OpenMRS
requires, and the Encounter without a `type`. The A08 and A03 handlers only looked
the patient up. The role of `hl7-sa` did not allow opening or closing a visit.
**Fix:**
- A01, A02, A04, A08: an unknown patient is registered with an "OpenMRS ID" from the
  OpenMRS generator, and the MRN of PID-3 as "Legacy ID". Without a first name
  OpenMRS cannot register: `AR`.
- A01 opens a "Facility Visit", unless a visit is open.
- A03 closes the open visit. Without one: `AR`, because nothing was closed, and a
  sender repeating an `AE` would end up closing the patient's next stay. With several,
  `AR` too: the gateway does not choose. The visit is noted on the message
  (`ref_id`) before it is closed, so that a message sent again after a lost answer
  acts on the same visit.
- A08 updates name, birth date and sex through the REST API, which only touches the
  fields sent; a FHIR update writes the whole patient and lost the month of an
  estimated birth date. An empty field changes nothing. `""` (delete) is not applied
  and the answer says so. A year alone does not replace a full date of that year.
- A02 is stored and answered `AA` with "Transfer not recorded": OpenHIS keeps no ward,
  so nothing is written in OpenMRS beyond an unknown patient.
- An MRN with a comma no longer finds the patient of one of its halves (in a FHIR search
  the comma means "or"), and an MRN held by several patients is refused (`AE`).
**Privileges:** six more for `hl7-sa`. OpenMRS and its bed and queue modules check them for
every visit; the calls were tried without them and refused. `Assign Beds` and `Edit
Admission Locations` are wider than the need: closing a visit frees the bed.
**Existing sites:** OpenMRS keeps roles in memory. Restart it once after
`openmrs-init` has run, otherwise A01 and A03 are still answered `AE`.
**Limits:**
- A visit starts and ends when the message is handled, not at PV1-44 / PV1-45. It has no
  location.
- The ids of the generator and of the visit type are those of the pinned OpenMRS image. A
  site that replaces its configuration must adapt `handlers.py`.
- Not sent to OpenMRS: middle name, address, phone, national number, other PID-3
  identifiers, patient class, ward, attending doctor, visit number.
**Tests:** `tests/unit/hl7/test_adt_openmrs.py`; e2e S7.10.

---

### DEF-057 — Anyone on the network can read and change laboratory data over IPv6  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected:** `infra/nginx/nginx.conf.j2`, profile `laboratory`
**Symptom:** `/oe-fhir-store/` answers without a token to any device that reaches the
server over IPv6, a link-local address included, and to any program on the server
itself. The store holds the patients and results of OpenELIS, and accepts writes.
`/openelis-fhir/` lets the same clients through, but OpenELIS then asks for a login.
**Root cause:** both routes are open to the container subnet, `172.28.0.0/16`. The
network has no IPv6, so Docker relays the IPv6 clients of the host itself, and they
arrive with the address of its gateway, `172.28.0.1`. IPv4 clients of other machines
keep their own address and were refused.
**Fix:** the gateway is refused before the subnet is allowed. No container uses it.
The e2e tests that relied on the opening now use the address of the container
(`openelis_store` fixture).
**Existing sites:** run `opm nginx`, then `make restart SVC=nginx`. A reload is not
enough after a `git pull`: the container keeps the file it started with. Check that
`curl -i http://localhost/oe-fhir-store/fhir/metadata` answers 403. If the server
could be reached over IPv6, treat the laboratory data as exposed.
**Tests:** `tests/unit/platform/test_env_wiring.py::test_machine_only_fhir_routes_refuse_the_docker_gateway`;
e2e S4.10.

---

### DEF-058 — The hub always reports itself as degraded  *(FIXED 2026-12-25 — validated on a local full stack)*

**Affected service:** `services/integration-hub/`
**Symptom:** `GET /api/health` answers `degraded` with OpenELIS "down" while OpenELIS
works, so a real outage cannot be told apart.
**Root cause:** the probe expects 200 from the FHIR `/metadata` of OpenELIS, which
redirects to the login page. Modules that the site does not run also counted as down.
**Fix:** the probe uses `/OpenELIS-Global/health`, which needs no login. Modules absent
from `OPENHIS_PROFILES` are left out of `upstreams`.
**Tests:** `tests/unit/integration-hub/test_hub_health.py`

---

### DEF-059 — No laboratory result leaves by HL7  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected services:** `services/hl7/`, `services/integration-hub/`
**Observed on:** 2026-12-25, code reading.
**Symptom:** no outbound ORU^R01 is ever built for a result of OpenELIS.
**Root cause:** the handler of `lab_result.ready` only reads Observations contained in
the report. OpenELIS stores them as separate resources, so the report counts as empty
and is skipped with a DEBUG line. The patient id of the event is also the one of
OpenELIS, not the MRN a receiver would know.
The manifest had settings for the address of a receiver (`ORU_MLLP_HOST`,
`ORU_MLLP_PORT`), but no code read them.
**Fix:** nothing leaves until the site sets `ORU_MLLP_HOST` in `.env`. Then each result
validated or corrected in OpenELIS is sent there as an ORU^R01.
- The hub gives the gateway a complete result: `GET /api/context/lab-results/{id}`, with the
  number of the patient at the hospital, the unit and the label of the specimen. When one of
  these is not certain, it refuses and says why.
- `services/hl7/results_out.py` keeps the results in its database until the receiver answers,
  and sends them in order. A refusal is an `error` in the page of the HL7 gateway, where an
  administrator can send the result again: always its latest version.
- `lab_result.ready` is now published when the hub reads the result, no longer after OpenMRS
  accepted it. OpenMRS refuses the tests that its dictionary does not have (DEF-085), and a
  site can run without the `emr` profile.

**To know:**
- One message per test, without encryption: inside the network of the hospital only, or through
  a VPN or a TLS proxy.
- OBR-3 is the id of the report, the same for its corrections (`C` in OBX-11). The number on the
  label is in SPM-2. A test without LOINC code has its name as a local code.
- OBX-7 and OBX-8 (range and flag) are empty: OpenELIS does not give them.
- A result validated before the address was set is not sent.
- A result cancelled in OpenELIS after it was sent is not announced: the laboratory must tell
  the receiver.
- A patient registered by the laboratory, unknown to OpenMRS, needs a "Unique Health ID number"
  in OpenELIS: the receiver could not tell who it is.
- `POST /api/send/adt` and `/oru` still write a message without sending it, as before.

**Tests:** `tests/unit/hl7/test_results_out.py`, with a real MLLP receiver;
`tests/unit/integration-hub/test_lab_results_context.py`; e2e S2.7.

---

### DEF-060 — OpenELIS makes no order from an OpenMRS laboratory order  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/integration-hub/`, `compose/profiles/laboratory.yml`, `infra/openelis/`
**Symptom:** since DEF-052 the hub stored the orders of OpenMRS in the FHIR store of OpenELIS, under
the right patient. OpenELIS did not read them: the laboratory still typed each order in.
**Root cause:** OpenELIS imports an order when it finds a FHIR `Task` addressed to it. The hub wrote
none, OpenELIS was not told where to look, and its entry form hid the incoming orders.
**Fix:**
- The hub writes the order, its `Task` and the prescriber in one transaction, once: OpenELIS rejects
  as a duplicate an order that it is asked for again.
- `remote.source.uri` and `remote.source.identifier` are set in `compose/profiles/laboratory.yml`.
  OpenELIS looks for new orders every two minutes, and lists them in *Order → Electronic Orders*.
  The entry form is filled with the patient, the test, the priority and the prescriber; the
  laboratory adds its number and the site.
- `infra/openelis/SystemConfiguration.properties` turns on the option "external orders" and turns off
  "National ID required": OpenMRS gives no national number, and the form could not be saved without
  one. OpenELIS applies this file at each start, over what was changed in its administration pages.
- An order that OpenELIS rejects is audited once by the hub, as `order_rejected`. OpenELIS keeps it
  in its list, as `NonConforming`.

**To do on each site:** OpenELIS rejects an order when no active test has its LOINC code. In the
catalogue it comes with, 36 of the 180 active tests have one (23 codes: blood count, HIV, a few
others) and no panel has one. The laboratory must complete its catalogue; `order_rejected` tells
which orders were missed. Creatinine is one of them.
**Limits:**
- OpenELIS also rejects an order for a patient without a birth date, or whose sex is not male or
  female.
- An order stopped in OpenMRS after it was sent stays in OpenELIS, which has no way to cancel it. See DEF-108.
- Orders sent before this version are not sent again: enter them by hand.

**Existing sites:** `make up` recreates OpenELIS; allow a few minutes.
**Tests:** `tests/unit/integration-hub/test_order_routing.py`, `test_adapters_raise.py`;
`tests/unit/platform/test_env_wiring.py`; e2e S2.5 and S2.7.

---

### DEF-061 — Nobody can sign in to OpenMRS after a fresh installation  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `emr` profile, first boot and OpenMRS upgrades that change its database
**Symptom:** `/openmrs/oauth2login` answers 404 until OpenMRS is restarted, although its
container is healthy.
**Root cause:** the `oauth2login` module can add its page only while Tomcat starts. When
OpenMRS installs itself, it loads its modules after that; the module logs one
unreadable line and goes on.
**Fix:** `infra/openmrs/start.sh` starts OpenMRS once more, in the same container, when
the page is missing (up to one minute). The health check now asks for that page too.
**Tests:** `tests/unit/platform/test_openmrs_start.py`, e2e S4.12

---

### DEF-062 — The DICOM viewer (OHIF) is a blank page  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `infra/nginx/nginx.conf.j2`, `imaging` profile
**Symptom:** `/ohif/` loads and shows nothing.
**Root cause:** OHIF asks for its files at the root of the site, and nginx forwards only
some of them: not `lib-react.bundle.*`, `lib-router.bundle.*`, `compute.bundle.*`,
`sw.js`, `manifest.json`, `assets/`, `ort/` or `dicom-microscopy-viewer/`.
**Fix:** the route takes every `*.bundle.*` file and these folders. `sw.js` stays closed:
a service worker at the root of the site would control every application.
**Tests:** `tests/unit/platform/test_module_access.py`, e2e S3.9

---

### DEF-063 — OpenELIS shows `{"success":true}` after a Keycloak sign-in  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `infra/openelis/CustomSSOAuthenticationSuccessHandler.java`
**Symptom:** the user is signed in but stays on that raw text. `/OpenELIS-Global/`, the
link of the portal, then shows the login page; `/OpenELIS-Global/Home` works.
**Fix:** a browser sign-in ends on `/OpenELIS-Global/Home`, and the portal opens that page.
**Tests:** `tests/unit/platform/test_module_access.py`

---

### DEF-064 — OpenELIS is reported healthy when it is dead  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `compose/profiles/laboratory.yml`
**Symptom:** when the application fails to start, its container stays "healthy".
`openelis-init` then runs too early and changes no password, and the hub is refused (401).
**Root cause:** the health check accepts any redirect, and a dead OpenELIS redirects
every request.
**Fix:** the check reads `/OpenELIS-Global/health` and wants `"UP"`. `openelis-init` ends
in error when the account does not exist.
**Tests:** `tests/unit/platform/test_module_access.py`

---

### DEF-065 — No patient ever reaches Odoo  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `services/integration-hub/app/services/odoo.py`
**Symptom:** each patient is audited as failed for Odoo, retried five times, then given up.
**Root cause:** the hub writes a field `patient_rank`, which Odoo does not have.
**Fix:** the field is removed.
**Existing sites:** the patients already given up are still in the queue of the hub. An
administrator sends them with `POST /integration-hub/api/atomfeed/trigger`.
**Tests:** `tests/unit/integration-hub/test_patient_mrn.py`, e2e S1.9

---

### DEF-066 — Staff who sign in to Odoo with Keycloak do not get into Odoo  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `infra/odoo/auth_oauth_res_users.py`, `infra/odoo/setup_oidc.py`,
`services/admin/provisioning.py`, `compose/base.yml`, `infra/portal/index.html`
**Symptoms:**
- The sign-in succeeds, then the user is sent to the OpenHIS portal.
- Anyone who reaches the site can create an external Odoo account on `/web/signup`,
  without Keycloak.
- Deactivating a user in the admin dashboard leaves the Odoo account open.

**Root causes:**
- Odoo creates every user as external. `setup_oidc.py` announced a mapping of the Keycloak
  roles, but only wrote it in its log; its Inventory group did not exist, as the module was
  not installed.
- Odoo's sign-in module opens the public sign-up when it is installed.
- The admin service never had the Odoo password, and said nothing.

**Decision (Reda, 2026-12-26):** `admin` administers Odoo, `pharmacist` uses the stock, nobody
else has access.
**Fix:**
- The roles are read at each sign-in. `admin` has the rights of Odoo's own administrator,
  `pharmacist` those of an Inventory user. Without one of these roles the sign-in is refused
  and the account is closed, with its open sessions.
- Rights added by hand in Odoo are kept, except administration.
- `odoo-init` installs Inventory and closes the public sign-up.
- The dashboard closes the account that the Keycloak sign-in made. It no longer tries to create
  one: Odoo does it at the first sign-in.

**Limit:** taking a role away in Keycloak acts at the next sign-in; an open Odoo session lasts
up to 7 days. To close it at once, deactivate the user in the dashboard, or archive the user
in Odoo.
**Existing sites:** `make up` installs Inventory and closes the public sign-up. In Odoo,
Settings → Users, look for portal users that you do not know and archive them. A user whose
e-mail is already the login of such an account cannot sign in until it is deleted.
**Tests:** `S4.15` to `S4.18` (the e2e job now includes Odoo),
`tests/unit/admin/test_admin_deprovision.py`, `tests/unit/platform/test_module_access.py`,
`tests/unit/platform/test_env_wiring.py`

---

### DEF-067 — Odoo is left without its set-up on a slow machine  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `infra/odoo/setup_oidc.py`
**Symptom:** after an installation, `odoo-init` has ended in error ("Failed to create
database") and Odoo has no Keycloak sign-in.
**Root cause:** the script waited 30 seconds for Odoo to create its database. It took 37
on a busy workstation, and nothing tries again.
**Fix:** it waits up to 5 minutes.
**Existing sites:** `make up` runs `odoo-init` again, which finishes the set-up.
**Tests:** `tests/unit/platform/test_module_access.py`

---

### DEF-068 — The DICOM viewer says "No studies available" when the portal session is over  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `infra/portal/`, `infra/ohif/app-config.js`, `infra/nginx/nginx.conf.j2`; OHIF,
Orthanc Explorer and the pages that use the token of the portal (HL7, analytics, AI
controller, simulator)
**Symptom:** a user who closed the tab of the portal, or opens the viewer from a bookmark,
sees an empty list of studies and no error. A clinician may believe that there is no image.
**Root cause:** the `openhis_token` cookie holds a token valid for 5 minutes, and only the
page of the portal wrote and renewed it. After that `/orthanc/` answers 401, which OHIF and
Orthanc Explorer show as an empty list. They do the same with any other failure.
**Fix:**
- `/session.js` signs the user in and renews the cookie while the page is open. The portal,
  the viewer and the four pages load it. A message appears when the session ends.
- The viewer and Orthanc Explorer show a message when a request for the studies is refused
  or gets no answer.
**Limits:** Orthanc Explorer does not renew the cookie by itself: without the portal, its
message comes after 5 minutes. When Keycloak has just stopped, the viewer can stay blank for
up to one minute before its message.
**Tests:** `tests/unit/platform/test_page_session.py` (needs Node), e2e S3.10

---

### DEF-069 — A patient without a sex never reaches OpenELIS  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `services/integration-hub/app/services/openelis.py`; patients created in the MPI,
where the sex is optional (OpenMRS requires one, and sends `unknown` itself)
**Symptom:** the hub retries, then gives up: "OpenELIS refused the patient, maybe for a name…".
**Root cause:** OpenELIS fails on a FHIR Patient that has no `gender`; the hub left the field
out when the sex is not known. OpenELIS has fixed this in a later version than ours.
**Fix:** the hub creates the patient with the FHIR value `unknown`, which OpenELIS keeps as "no
sex". It is not sent on an update, where it would erase the sex that the laboratory knows.
**Existing sites:** to send a patient refused before this fix, save its record again in the MPI.
**Limit:** when the sex becomes known later, the laboratory enters it in OpenELIS: the hub does
not change a record that OpenELIS already has.
**Tests:** `tests/unit/integration-hub/test_openelis_patient_link.py`, e2e S1.10

---

### DEF-070 — RIS, MPI and admin sign the user out after 5 minutes  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `services/{ris,mpi,admin}/static/index.html`
**Symptom:** the first action after 5 minutes brought back the sign-in page. In the RIS, the
report being written was lost. Opened without the portal, the RIS also said "Orthanc
unreachable" when Orthanc was running.
**Root cause:** these pages had a sign-in of their own, which never renewed its token.
**Fix:** they use `/session.js` (DEF-068) and renew the token before each request. When the
session is over, the page stays on screen so that the text can be copied. The settings of the
old sign-in are removed: `GET /api/auth/config`, `KEYCLOAK_SPA_CLIENT_ID` and the Keycloak
client `openhis-admin-spa`.
**Existing sites:** the pages work without any change, but delete the client
`openhis-admin-spa` in Keycloak. Nothing uses it any more, and on a site installed with
v0.6.0-alpha or earlier it redirects to any address (DEF-034):

```bash
KC="docker compose -f compose/base.yml exec keycloak /opt/keycloak/bin/kcadm.sh"
$KC config credentials --server http://localhost:8080/keycloak --realm master --user <KEYCLOAK_ADMIN>
$KC delete clients/002d5c78-5a38-41d3-be09-88ba10e6af8b -r openhis
```

**Limit:** the text of a report is not kept if the user reloads the page without copying it.
**Tests:** `tests/unit/platform/test_page_session.py`

---

### DEF-071 — Keycloak is always reported healthy  *(FIXED 2026-12-26 — validated on a local full stack)*

**Affected:** `compose/base.yml`
**Symptom:** `make health` says that Keycloak is healthy while it starts, and even when it
crashes on its realm: nobody can sign in. OpenELIS, which waits for a healthy Keycloak, did
not wait. In CI the smoke job passed, or not, by chance.
**Root cause:** the health check was `/bin/true` (F#18, first point of T-23).
**Fix:** the health check asks Keycloak for the `openhis` realm.
**Existing sites:** `make up` recreates Keycloak once; users and passwords are kept.
**Tests:** `tests/unit/platform/test_env_wiring.py`, `tests/smoke/test_stack_health.py`

---

### DEF-072 — The smoke and e2e jobs of CI never test the platform  *(FIXED 2026-12-26 — both jobs pass on GitHub: 5 smoke tests; 88 e2e tests, 3 skipped)*

**Affected:** `.github/workflows/ci.yml`
**Symptom:** every build of `master` fails, and a green smoke job proves nothing.
**Root causes:**
- Smoke: the four tests were skipped, because `--smoke` was not given. The realm was not
  rendered either, so Keycloak crashed in a loop; the job passed when Docker looked at it
  between two crashes (DEF-071).
- E2E: `opm demo-render` refuses the `.env` that the job writes, since DEF-030. Two test
  files also imported `tests.e2e.conftest`, which exists with `python -m pytest`, not with
  `pytest`, the command of the job.

**Fix:** both jobs install the platform as in the quickstart, with `opm init`. The e2e job
shows the logs of every service when it fails, no longer those of `base` only.
The smoke job now also runs on every pull request.
**Limit:** the e2e job (17 minutes) runs on `master` and on demand, not on pull requests.

---

### DEF-073 — The admin dashboard cannot create a user  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/admin/static/index.html`, `services/admin/keycloak_client.py`,
`services/admin/routers/identity.py`
**Symptoms:**
- "+ Create" always fails with a 422 error.
- When Keycloak refuses a user, for example because the name is taken, the API answers
  "Keycloak unavailable".
- The link to the Keycloak console leads to the portal, and the roles of a user are never shown.
- Deactivating a user leaves the Keycloak session open. It is valid again if the user is
  reactivated.

**Root causes:** the page sends `firstName` and `lastName` where the API expects `first_name`
and `last_name`, and never asks for the temporary password. The link says `/auth/` instead of
`/keycloak/`. Keycloak has no route `DELETE /users/{id}/sessions`, and nobody read its 404.
**Fix:**
- The page proposes a random temporary password and shows it once the user is created. The user
  must replace it at the first sign-in.
- The API gives the reason of Keycloak, with its status (400 or 409).
- Deactivating a user ends the Keycloak sessions, and fails visibly if it cannot.

**Limit:** a token already given stays valid until it expires (5 minutes).
**Tests:** `S4.19`, `tests/unit/admin/test_admin_users_page.py` (the page runs in Node and the
API receives what it sends)

---

### DEF-074 — Staff other than `admin` cannot work in OpenMRS and OpenELIS  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `infra/openmrs/`, `infra/openelis/CustomSSOAuthenticationSuccessHandler.java`,
`infra/nginx/`, `services/admin/provisioning.py`
**Symptoms:**
- A new `clinician` signs in to OpenMRS, then cannot see any patient.
- A new `lab-tech` enters OpenELIS but cannot enter an order or a result. A second `admin`
  is refused everywhere.
- **Anyone with a Keycloak account, even a `patient`, could sign in to OpenELIS and read the
  identity and the results of every patient**: OpenELIS shows them to whoever is signed in.
- After the sign-in, OpenMRS opens its old interface.

**Root cause:** both applications create the account at the first sign-in, without any right: the
Keycloak roles are not used.
**Fix:** the Keycloak roles give the rights, at each sign-in:

| Keycloak role | OpenMRS | OpenELIS |
|---|---|---|
| `admin` | everything | everything |
| `clinician` | registers patients and keeps their record; no administration | reads the reports |
| `lab-tech` | no right | orders, results, validation and reports, in every section |
| other | no right | no entry |

- OpenELIS: the rights are in the table `RIGHTS` of the sign-in class. For other rights, create
  Keycloak roles that start with `openelis-`, for example `openelis-Validation-Hematology` (one
  section), `openelis-Results-AllLabUnits` (every section) or `openelis-Audit Trail`.
- OpenMRS: `infra/openmrs/init/20-staff-roles.sql` creates the OpenMRS roles `admin` and
  `clinician`. A Keycloak role that has the name of another OpenMRS role gives that role. The
  standard ones ("Organizational: Doctor"…) can change users and roles: do not give them to
  staff who must not administer OpenMRS.
- OpenMRS changes the roles just after it opens the session, so nginx makes the browser sign in
  to OpenMRS twice, one second apart. OpenMRS no longer receives the e-mail address: it refuses
  some, like `name@hospital.local`, and the roles with it.
- The admin service no longer tries to register new users in both applications: every attempt was
  refused, and neither needs it. `POST /api/identity/users` no longer answers `provisioned`.

**Limit:** a role taken away in Keycloak is lost at the next sign-in, not in a session already open.
**Existing sites:** `opm render-infra`, `opm nginx`, `make up`, then
`make restart SVC="openmrs openelis"` (several minutes).
Give each member of staff the right Keycloak role first: the rights given by hand in OpenMRS are
replaced by those of Keycloak, and those given in OpenELIS never counted after a Keycloak
sign-in (the workaround that this entry gave for OpenELIS did not work).
**Tests:** `S4.20` to `S4.23`, `tests/unit/platform/test_module_access.py`,
`tests/unit/admin/test_admin_deprovision.py`

---

### DEF-075 — A deactivated user stays signed in to OpenMRS and OpenELIS  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/admin/routers/identity.py`, `services/integration-hub/`,
`infra/openmrs/`, `infra/openelis/`
**Symptom:** after "Disable" in the dashboard, a session already open in OpenMRS or OpenELIS still
worked, until 30 minutes passed without using it.
**Root cause:** both applications ask Keycloak at the sign-in only, and nobody told them: the event
`identity.user-disabled` had no subscriber. Neither has a function that ends the session of
someone else.
**Fix:**
- `close-sessions.jsp`, added to each application, ends the sessions of one user. Only an
  administrator of the application can call it.
- The integration-hub calls it when it receives `identity.user-disabled`. The result is in its audit
  (`sessions_closed`, `sessions_not_closed`). An application that does not answer is tried again,
  like any other write of the hub.
- The dashboard says so when the event cannot be sent: the user is disabled, but may still be working.
  "Disable" can be used again.

What the user sees: the page stays on the screen, but nothing can be read or saved any more. The
next page that opens is the login page.

**Limit:** only "Disable" in the dashboard ends the sessions. A user disabled in the Keycloak console
stays signed in as before: use the dashboard, also for a user who is already disabled.
**Existing sites:** `make up` recreates OpenMRS and OpenELIS (several minutes).
**Tests:** `S4.24`, `tests/unit/integration-hub/test_user_sessions.py`,
`tests/unit/admin/test_admin_identity.py`, `tests/unit/platform/test_module_access.py`

---

### DEF-076 — The Keycloak console opens with `admin` / `admin`  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `compose/base.yml`, `.env.example`, `platform/opm.py`
**Symptom:** when `.env` does not set `KEYCLOAK_ADMIN_PASSWORD`, anyone who reaches the public address
can administer every account of the site. `opm init` sets it; `opm demo-render` and an `.env` made by
hand did not.
**Root cause:** the default value in Compose (F#19, second point of T-23). Also, `opm render-infra`
accepted an `.env` that still held `CHANGE_ME_BEFORE_DEPLOY`, and `.env.example` presented the public
passwords of OpenMRS and OpenELIS as usable.
**Fix:**
- Compose refuses to start without `KEYCLOAK_ADMIN_PASSWORD`, and `.env.example` leaves it empty.
- `opm demo-render` writes a generated one in `.env` when there is none.
- `opm render-infra` and `opm set-address` refuse an `.env` that still holds
  `CHANGE_ME_BEFORE_DEPLOY`, or an empty value that they need.

**Limit:** without `OPENMRS_PASSWORD`, `OPENELIS_PASSWORD` or `ODOO_ADMIN_PASS` in `.env`, these
applications still start with their public password. `opm init` sets all three.
**Existing sites:** Keycloak reads this password at its first start only, and before DEF-030 it never
received the one of `.env`: the console may still open with `admin` / `admin`. Set
`KEYCLOAK_ADMIN_PASSWORD` in `.env` (not with `opm init`, which replaces every password), run
`make up`, then:

```bash
docker compose -f compose/base.yml exec keycloak bash -c '/opt/keycloak/bin/kcadm.sh set-password \
  -r master --username "$KEYCLOAK_ADMIN" --new-password "$KEYCLOAK_ADMIN_PASSWORD" --no-config \
  --server http://localhost:8080/keycloak --realm master --user "$KEYCLOAK_ADMIN" --password admin'
```

It replaces the password `admin` by the one of `.env`. `Invalid user credentials` means that the
password was no longer `admin`: there is nothing to do.
**Tests:** `tests/unit/platform/test_keycloak_compose.py`, `test_env_wiring.py`, `test_render_infra.py`

---

### DEF-077 — Orthanc does not work with the production file  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `compose/overrides/production.yml`, `infra/orthanc/orthanc.production.json`
**Symptom:** on a site with the `imaging` profile, the command of the quickstart for production stopped
Orthanc: no more images. On a site without this profile, it started an Orthanc that stopped at once.
**Root cause:** the production file also described Orthanc, but without the settings of `imaging.yml`,
which the command does not name. With both files, Orthanc asked for a password (401) that no other
service has a setting to send: this password never worked.
**Fix:** the production file changes services of `base.yml` only, and leaves Orthanc alone. As in the
other modes, nginx checks the Keycloak role of everyone who reads the images.
**Limit:** Orthanc has no password of its own: the containers of the platform and the accounts of the
server read the images without one. See the checklist in `docs/explaining_the_project/security.md`.
**Existing sites:** `make up` starts Orthanc again. The production file itself is gone since DEF-078.
**Tests:** `tests/unit/platform/test_keycloak_compose.py`

---

### DEF-078 — `make up` puts Keycloak back in development mode  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `compose/base.yml`, `compose/overrides/production.yml`
**Symptom:** on a site in production mode, the next `make up` or `opm up` started Keycloak with
`start-dev` again, without a warning.
**Root cause:** the mode was in a separate file, `compose/overrides/production.yml`, that `make`, `opm`
and `scripts/restore.sh` do not name.
**Fix:** Keycloak runs in production mode (`start`) on every installation, and the separate file is
removed: nothing else in it had an effect. It gave Keycloak a certificate that nobody used, since
nginx serves the HTTPS. CI now tests the mode that the sites use.
**Existing sites:** `make up`, without the production file. Keycloak is recreated: users and passwords
are kept, and everybody signs in again.
**Tests:** `tests/unit/platform/test_keycloak_compose.py`

---

### DEF-079 — `make up` closes the HL7 port of the site  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `compose/base.yml`, `compose/overrides/mllp-public.yml`
**Symptom:** on a site that had opened port 2575 with the documented command, the next `make up`
closed it without a warning: the analysers and the other HL7 senders could not connect any more.
**Root cause:** the one of DEF-078: the port was opened by a separate file that `make`, `opm` and
`scripts/restore.sh` do not name.
**Fix:** `OPENHIS_MLLP_PORT` in `.env` opens the port, for every command, and the separate file is
removed. `2575` opens it on every address of the server, `192.168.1.10:2575` on one only. Empty, the
default, closes it to other computers as before.
**Existing sites:** if the port was open, write `OPENHIS_MLLP_PORT=2575` in `.env`, then `make up`.
**Tests:** `tests/unit/platform/test_env_wiring.py`, `S7.6`

---

### DEF-080 — Every account of the server can read the passwords  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `platform/opm.py`, `platform/infra_render.py`
**Symptom:** `opm init` wrote `.env` with the usual rights of the server (644 or 664): any account of
the server could read every password of the platform. A folder that is closed itself, such as a home
folder on Ubuntu 22.04, hid the problem; `/opt` does not.
**Root cause:** nothing set the rights. The Keycloak realm that `opm init` renders was open too, and
it holds `ADMIN_PASS` and the client secrets: closing `.env` alone would have protected nothing.
**Fix:** `opm` gives `.env` to its owner only (600), each time it writes it. The three rendered files
(realm, `oauth2.properties`, `extra.properties`) stay readable, because the containers read them with
accounts of their own, but their folders are closed (700). Rights that already leave the other
accounts out, such as 640 for a group of administrators, are kept.
**Existing sites:** `chmod 600 .env && chmod 700 infra/keycloak infra/openmrs infra/openelis`, without
a restart. If people who must not know the passwords have an account on the server, change them.
**Tests:** `tests/unit/platform/test_opm_init.py`

---

### DEF-081 — Every account of the server can read the backups  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `scripts/backup.sh`
**Symptom:** `make backup` wrote the database dumps with the usual rights of the server (files 644,
folders 755). Any account of the server could read the patients in them, and the password hashes. As
for DEF-080, a parent folder that is closed hid the problem.
**Root cause:** the script never set the rights of what it creates.
**Fix:** `umask 077` in `backup.sh`: only the account that makes a backup, and root, can open its
folder.
**Existing sites:** the older backups stay open until `chmod 700 backups`, or the folder given in
`BACKUP_DIR`. Another account can no longer copy or restore the new ones: use the account that makes
them, or root.
**Tests:** `tests/unit/platform/test_backup_scripts.py`

---

### DEF-082 — A patient registered during a hot backup is twice in OpenELIS after the restore  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `scripts/backup.sh`
**Symptom:** seen on a real restore: a patient had reached OpenELIS while `make backup` was running.
After the restore, OpenELIS held two records with the same OpenMRS id. A patient could also be
missing in the MPI for good. With patients registered all along a backup, 46 of the 60 in the copy
of OpenELIS were not in the copy of its FHIR store, and 2 were noted as sent but not in the MPI's.
**Root cause:** a hot backup copied the databases one after the other, each at its own moment.
OpenELIS writes a patient in its database and in the FHIR store, where the hub looks for it; the
store was copied 19 seconds earlier, more on a large site. The list of what the hub has sent, in
Redis, was copied after the MPI: the hub would never have sent these patients again.
**Fix:** the two databases of OpenELIS are copied together, 3 to 41 ms apart in 12 measures, whatever
their size. What the hub has sent is copied before everything else: after a restore it sends again
what the other copies may already have, which changes nothing there.
**Limit:** a patient registered in the very instant of the copy can still be in one database only.
`--cold` is the only mode without this risk.
**Existing sites:** nothing to do. The backups made before keep the defect: after restoring one, look
in OpenELIS for the patients registered while it was made.
**Tests:** `tests/unit/platform/test_backup_scripts.py`

---

### DEF-083 — OpenELIS loses the link between its patient and the one of OpenMRS  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `infra/openelis/init/`, `compose/profiles/laboratory.yml`
**Symptom:** once the laboratory had saved an order for a patient of OpenMRS, no result of this
patient went back: `result_route_failed`, "linked to no OpenMRS patient". The next change of the
patient in OpenMRS would have made a second record in OpenELIS.
**Root cause:** the hub writes the OpenMRS id in the "ST" number of the patient. The patient form of
OpenELIS does not show this number, and empties it when it is saved. The entry form of an order
contains the patient form.
**Fix:** a rule in the database of OpenELIS, set by `openelis-init`, keeps the "ST" number when it
would be emptied. It can still be changed.
**Existing sites:** `make up` sets the rule. The links already lost do not come back: for these
patients, enter the results in OpenMRS by hand.
**Tests:** `tests/unit/platform/test_env_wiring.py`; e2e S2.7.

---

### DEF-084 — OpenMRS refuses every real result of OpenELIS  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/integration-hub/app/worker.py`
**Symptom:** `result_route_failed`, HTTP 400, for each result that the laboratory validates.
**Root cause:** the report of OpenELIS is based on a request of its own (`basedOn`), and OpenMRS
refuses a reference to a request that it does not have. DEF-054 was validated with reports written
by hand in the FHIR store, without this reference.
**Fix:** the hub leaves `basedOn` out.
**Existing sites:** `POST /integration-hub/api/atomfeed/trigger` sends the refused results again.
**Tests:** the simulated OpenMRS of `tests/unit/integration-hub/conftest.py` now refuses them too;
e2e S2.7 validates a real result.

---

### DEF-085 — The values of the laboratory results do not reach OpenMRS  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/integration-hub/app/worker.py`, `app/services/openelis.py`
**Symptom:** the clinician sees in OpenMRS that a haemoglobin is final, not that it is 7.9 g/dL.
**Root cause:** the values are in Observations of the FHIR store of OpenELIS, that the report only
refers to. OpenMRS drops these references. For HL7 results, the hub already writes the Observations
in OpenMRS (DEF-044).
A corrected result did not arrive either: OpenELIS writes a new version of the Observation and leaves
the report as it was, and the hub only looked for new reports.
**Fix:** `app/lab_results.py` files each value as an Observation linked to its report, with the rules
of DEF-044 (now in `app/concepts.py`): one concept with the LOINC code, the same unit, never a
converted or rounded number. OpenELIS keeps most results as text, without their unit (the whole blood
count): the hub reads it in the catalogue of OpenELIS, by LOINC code and name, because two tests share
a code with different units. A correction is sent once validated. It replaces the previous value, and
the report becomes `amended`. If OpenMRS cannot hold it, the previous value is removed all the same.
**When OpenMRS cannot hold a value:** its report is filed without it and the audit log says why
(`value_route_failed`). After five retries it waits for `POST /integration-hub/api/atomfeed/trigger`,
once the site has completed its dictionary.
**To know:**
- With the dictionary shipped with OpenMRS, haemoglobin works. MCV, lymphocytes (%) and monocytes (%)
  have a concept that refuses decimals. The other numeric tests that have a LOINC code in OpenELIS
  have no concept: OpenMRS refuses the report too (`result_route_failed`). The site decides what to
  add: it is its dictionary.
- A coded result (positive, negative…) is not sent: `not_supported`, once. OpenMRS has its own answers,
  and no code common to both says which one it is.
- OpenMRS computes the flag (low, high) from the ranges of its concept, not from those of OpenELIS.
- OpenELIS dates a result by the day: OpenMRS shows midnight UTC.
- While the laboratory corrects a result, the previous value stays in OpenMRS until the validation.
- The value is not linked to its order. OpenMRS accepts `basedOn` only if the reference has a `type`;
  without it, it answers 500.
- Existing sites: the results of the last 7 days are sent. A report that the hub had sent before, with
  the code of DEF-084, is then there twice, once without its value.

**Tests:** `tests/unit/integration-hub/test_result_routing.py`; e2e S2.6 and S2.7, which now corrects
the result. In Chrome, the results page of the patient shows the value, then only the corrected one.

---

### DEF-086 — The laboratory does not see the hospital number of a patient  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected service:** `services/integration-hub/`
**Symptom:** a patient of OpenMRS has no number in the screens of OpenELIS: the laboratory can only
compare the name and the birth date.
**Root cause:** the identifiers of OpenMRS have no `system`, which OpenELIS wants, so the hub leaves
them out (DEF-043). OpenELIS has a field for such a number (`pat_subjectNumber`).
**Fix:** the hub writes the MRN there. OpenELIS calls it "Unique Health ID number", and shows it in
the order entry form and next to the name of the patient in the results page.
- A new patient is created with it.
- A patient already in OpenELIS gets it with the next order: the hub adds it to the `Patient` of the
  FHIR store, in the transaction of the order, and OpenELIS imports both. The FHIR API of OpenELIS
  would have erased what only the laboratory knows. The update is refused if the laboratory changed
  the patient in between (`ifMatch`); the hub then tries again.

**To know:**
- A number typed by the laboratory is kept.
- A MRN with other characters than letters, digits, `-` and `/` is left out: the order entry form of
  OpenELIS would refuse to save the order.
- The list of incoming orders still shows no number: that page only has the national ID.

**Tests:** `test_openelis_patient_link.py`, `test_order_routing.py`; e2e S2.7. In Chrome, the form shows
the number of a new patient and of an old one, and saves both.

---

### DEF-087 — Laboratory results are lost when many are validated at once  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `services/integration-hub/app/services/openelis.py`
**Symptom:** none. Some results never reach OpenMRS, and nothing says so.
**Root cause:** each cycle read the 50 latest reports. A blood count makes 15 of them: with four
validated in the same minute, or during a stop of the hub, the oldest were never read.
**Verified:** of 60 reports written at once, the query of the hub returned 50.
**Fix:** the hub reads every result since the last one that it saw, as it does for orders (DEF-052).
**Tests:** `test_result_routing.py`; on a local stack, 120 results written at once were all in OpenMRS
30 seconds later, once each.

---

### DEF-088 — The account of a patient opens the data of the staff  *(FIXED 2026-12-27 — validated on a local full stack)*

**Affected services:** `services/admin/`, `services/mpi/`, `services/hl7/`, `services/integration-hub/`
**Symptom:** a Keycloak account with the `patient` role only, or without any role, can
- read every HL7 message, and send some: an inbound one creates patients and closes visits;
- find any patient in the MPI (`/mpi/fhir/Patient`), and add or remove cross-references;
- read the audit logs of the hub and of the platform;
- change the configuration of the platform, its registry, its profiles and its announcements.

**Root cause:** these routes asked for a valid token, whatever its role. In the admin service this was
meant for a token of `opm`, which has never existed: `opm` sends none.
**Fix:** each route asks for a role, the same as its neighbours already did.

| Routes | Roles |
|---|---|
| `/admin/api/*` | `admin`; any account can read the announcements |
| `/hl7/api/*` | `clinician`, `radiologist`, `lab-tech`, `admin`, `internal-sync`; sending a result again: `admin` |
| `/mpi/fhir/*`, `GET /mpi/api/crossref` | the same five |
| `POST /mpi/api/crossref` | `clinician`, `admin`, `internal-sync` |
| `DELETE /mpi/api/crossref/{id}` | `clinician`, `admin` |
| `GET /integration-hub/api/audit` | `admin` |

**To know:**
- `pharmacist` loses these pages. It already had no access to the list of patients of the MPI.
- Patients of the portal have no Keycloak account. This concerns the accounts created with the
  `patient` role in the admin page, and those without a role.

**Existing sites:** another software that calls these routes with its own Keycloak client needs the
role `internal-sync`, or it now gets a 403.
**Tests:** `tests/auth/test_every_service_rejects_no_token.py` calls every route of every service with
such an account; a new route without a role fails it. `tests/unit/admin/test_admin_auth_enforcement.py`;
e2e S4.25.

---

### DEF-089 — Settings and security advice that change nothing  *(FIXED 2026-12-27 — validated on a local stack)*

**Affected:** `.env.example`, `compose/`, `docs/explaining_the_project/security.md`, `data-retention.md`
**Symptom:** a site follows the security checklist and believes that it is protected.
- `MLLP_TLS_CERT` and `MLLP_TLS_KEY` were to encrypt the HL7 messages. Nothing reads them: the
  messages travel in clear.
- `AUDIT_RETENTION_DAYS`, `PATIENT_DATA_RETENTION_YEARS` and a route to archive the audit log: nothing
  of this exists.
- "Require SSL: all requests" in Keycloak stops the platform: each service gets a 403, "HTTPS
  required" (tried on a local stack).
- `KC_DB`, `SECRET_KEY`, `JWT_SECRET`, `REDIS_STREAM_MAXLEN`, the stream `openhis.audit`: they do not exist.
- `MLLP_MAX_MSG_BYTES`, `MPI_MATCH_THRESHOLD`, `MPI_FHIR_SYSTEM`, `LOG_LEVEL`, `LOG_FORMAT` and `ENV` in
  `.env` never reached the containers.

**Fix:** Compose gives these last six to the services. The settings that nothing reads are out of
`.env.example`, and both pages say what the platform does today.
**To know:**
- A value that a site had written for one of these six takes effect at the next `make up`.
- `ENV=production` stops the DICOM simulator, as its code intended. `opm init` writes `development`.
- `DEV_MODE` still does not reach the containers, on purpose: it disables the validation of the tokens.

**Tests:** `tests/unit/platform/test_env_wiring.py`: every setting of `.env.example` is read somewhere,
and both pages only name settings that exist.

---

### DEF-090 — A cold backup leaves the realm export out  *(FIXED 2026-12-27 — validated on a real Keycloak 24)*

**Affected:** `scripts/backup.sh`
**Symptom:** `make backup ARGS="--cold --keycloak-export"`, the command of the quickstart, ends well
but has no `keycloak/` folder. One line among many says "skipping realm export".
**Root cause:** the script stops the platform first, and the export needs a Keycloak that runs.
**Fix:** the export comes before the stop.
**To know:** since DEF-045 every backup has the volume of Keycloak, accounts included, so nothing was
lost. On v0.6.0-alpha there is no such volume: a cold backup has no account at all. Make a second
one with `--keycloak-export` only, as [upgrading-to-0.7.md](../upgrading-to-0.7.md) says.
**Tests:** `tests/unit/platform/test_backup_scripts.py`

---

### DEF-091 — The settings and the profile switches of the dashboard change nothing  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `services/admin/routers/` (`config.py`, `profiles.py`, `platform.py`), `services/admin/database.py`
**Symptom:** an administrator believes that a setting is applied.
- The page "System Configuration" has eight settings, such as `maintenance_mode`,
  `max_login_attempts` and `hl7_mllp_enabled`. No service reads them.
- `POST /admin/api/profiles/enable` answers `Enabled ['emr']`, but writes a `.env` inside its own
  container, lost at the next start. No page of the dashboard calls it.
- `GET /admin/api/platform/profiles` says that no profile is active, and `/ram` always answers 512 MB.

**Root cause:** the container has neither the `.env` of the site nor the folder `platform/`.
**Fix:** the page, its API, `opm config` and the two switches are gone. The container gets
`OPENHIS_PROFILES` and the description of the profiles, so the readings are right.
**Why not make the services read them:** each of these settings already lives elsewhere.
`OPENHIS_MLLP_PORT` opens the HL7 port, each AI pipeline has its own trigger, the patient portal
blocks after five wrong answers. `critical_alert_email` announced alerts that nothing sends.
**To know:** the old table stays in the database of an existing site. Nothing reads it.
**Tests:** `tests/unit/admin/test_admin_platform.py`; e2e S5.15.

---

### DEF-092 — After a power cut, OpenELIS stays dead when its database starts later than itself  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `infra/openelis/entrypoint-wrapper.sh`, `compose/profiles/laboratory.yml`
**Symptom:** every page of OpenELIS redirects without end until someone restarts it. Docker shows the
container as unhealthy and does nothing about it.
**Root cause:** `make up` starts the database first. Docker itself, when the computer starts, starts
everything at once. The start script then looked for the address of the database only once, and Java
kept a list without it. Even with the address, OpenELIS does not try its database again after a
failed start: Tomcat goes on without the application.
**Fix:** the database and Keycloak have fixed addresses, which do not depend on who starts first. The
health check ends the container when it sees a dead OpenELIS; Docker starts it again.
**Tests:** `tests/unit/platform/test_env_wiring.py`; e2e S6.4.

---

### DEF-093 — An application that is down for more than a few minutes misses the patients, the orders and the results of that time  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `services/integration-hub/app/delivery.py`, `bus_consumer.py`; `openhis_sdk/bus.py`
**Symptom:** OpenELIS was down for 10 minutes; 70 of the 140 patients registered in the MPI meanwhile
never reached it, and nothing on the screens said so.
**Root cause:** the hub gave up after 5 tries, about 8 minutes, until an administrator called
`/api/atomfeed/trigger`. For a patient of the MPI, it was the bus that gave up, after less than
3 minutes: the event then went to `openhis:events:dlq`, which nothing reads.
**Fix:** the hub tries again for a week, at least once an hour. The patients of the MPI go through the
same queue as the rest. An event of the bus is given up after about an hour.
**To know:** the audit log has the first five failures, then `retry_continues`. `retry_exhausted`
means that the week is over. What is already in `openhis:events:dlq` on an existing site stays there:
see ADR 0005 to send it again.
**Tests:** `tests/unit/integration-hub/test_delivery_retry.py`, `test_bus_consumer_patient_synced.py`;
e2e S6.4.

---

### DEF-094 — An analysis of the AI controller that a restart interrupts stays "running" for ever  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `services/ai-controller/runner.py`, `main.py`
**Symptom:** the job stays `PENDING` or `RUNNING`, and the same image is not analysed again: it "has a
job". The container of the pipeline stays too. A simple restart of the service is enough.
**Root cause:** a job runs in the memory of the service, which did not look at its table when it started.
**Fix:** at its start, the service removes what the interrupted jobs left, and runs them again, one at a
time. A job waits about 5 minutes for Orthanc or the hub, which may be starting too.
**To know:** on an existing site, the jobs interrupted in the past run at the first start.
**Tests:** `tests/unit/ai-controller/test_interrupted_jobs.py`; e2e S6.4.

---

### DEF-095 — An image that arrives while the hub or the AI controller is down is never announced  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `infra/orthanc/plugin.py`
**Symptom:** the image is in Orthanc, but no analysis starts, OpenMRS has no trace of it and
`dicom.stored` is not published.
**Root cause:** Orthanc announced each image once, without a second try.
**Fix:** the plugin follows the log of changes that Orthanc keeps in its database, and notes there how
far it has told each of the two services. It goes on from that place after an outage, a power cut or a
new version of Orthanc.
**To know:** the first start with this version begins at the end of the log: the images missed before are
not announced. An image that a service refuses 30 times (5 minutes) is left out, with an error in
the log of Orthanc.
**Tests:** `tests/unit/orthanc_plugin/test_plugin_announce.py`; e2e S6.4.

---

### DEF-096 — A series of several images is analysed as soon as its first image arrives  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `services/ai-controller/main.py` (`trigger_instance`), `runner.py`
**Symptom:** the pipeline gets the images that are there when it starts: 11 of the 40 of a CT that the
simulator sends in less than a second, fewer with a real scanner. The result says "normal" about a
part of the scan, and nothing shows it. Radiographs of one image are not concerned.
**Fix:** the job is there at once, but starts when Orthanc says that the series is stable: no new image
for a minute (`StableAge`). When other images come after the analysis, because a power cut stopped the
transfer for instance, the series is analysed again, whole. The images that a pipeline makes and sends
to Orthanc start nothing.
**To know:** the result of a radiograph comes a minute later than before. A series analysed twice has two
results in OpenMRS if the site sends them there; the last one is about the whole series. On an existing
site, the CT and MR series analysed before this version were probably analysed in part.
**Tests:** `tests/unit/ai-controller/test_whole_series.py`; e2e S3.13.

---

### DEF-097 — A backup is not enough to have the site back on another machine  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `scripts/backup.sh`, `scripts/restore.sh`
**Symptom:** the backup did not have `.env`. On a new server, `opm init` makes other passwords and other
client secrets than those of the restored databases: nobody can sign in to OpenMRS, OpenELIS or Odoo,
and the services refuse each other. The restore also said "Restore complete" and started the
applications when a database could not be loaded.
**Fix:** the backup has `.env` and the certificate; `restore.sh` uses them on a machine that has none, and
stops when the machine has other passwords (`--backup-env` replaces them). The volumes of the databases
are recreated, so that nothing of the previous ones stays. A dump that cannot be loaded is an error, and
the applications are not started.
**To know:** a backup now opens everything: keep the copies as safe as the server. For a backup made by
version 0.7 or older, keep the `.env` of the site with it.
**Tests:** `tests/unit/platform/test_backup_scripts.py`; a full site restored on an empty machine
(ST-05).

---

### DEF-098 — A site without any module starts all of them  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `Makefile`, `scripts/backup.sh`, `scripts/restore.sh`, `compose/base.yml`, integration-hub,
analytics
**Symptom:** `opm init` with `base` alone writes `OPENHIS_PROFILES=`. `make up` then started the five
modules, about 6 GB of memory, and the hub looked for OpenMRS and OpenELIS.
**Root cause:** an empty list was read as "not set", which means every profile.
**Fix:** empty means `base` alone, everywhere. Only an absent line means every profile.
**Tests:** `test_no_profile_is_not_every_profile`, `test_only_the_installed_applications_are_asked`.

---

### DEF-099 — The server keeps a second copy of each analysed image for ever  *(FIXED 2026-12-31)*

**Affected:** `services/ai-controller/runner.py`, `routers/jobs.py`
**Symptom:** each analysis copies its series from Orthanc to the volume `openhis_ai-jobs`, and nothing
deleted the copies: 2 GB after 110 analyses on the test site, and in every backup. A deleted job left its
files too, images of a patient included.
**Fix:** the copies go when the job ends. Those of older versions go at the first start. The list of the
analysed images stays (DEF-096 needs it), and so do the results of the pipeline. Deleting a job deletes its
files.
**Tests:** `tests/unit/ai-controller/test_long_run.py`.

---

### DEF-100 — A morning of images starts every analysis at once  *(FIXED 2026-12-31)*

**Affected:** `services/ai-controller/runner.py`
**Symptom:** each new series started its container at once, up to 32 of them, each with the right to 2 GB of
memory and 2 processors. On a server of 8 GB, the kernel then kills processes, the databases included.
**Fix:** two at the same time (`POC_MAX_PARALLEL` in `.env`). The others stay "pending" and follow.
**Tests:** `test_a_morning_of_images_does_not_start_every_container_at_once`.

---

### DEF-101 — The Java applications can take more than the memory of the server  *(FIXED 2026-12-31)*

**Affected:** `compose/base.yml`, `compose/profiles/emr.yml`, `laboratory.yml`; the memory estimates of
`opm`, of the dashboard and of the guides
**Symptom:** without a limit, Keycloak allows itself 70 % of the memory of the server, and OpenMRS, OpenELIS
and its FHIR store 25 % each: 145 % together. The guide recommends the first three modules on 8 GB. It
also announced 3.75 GB for them; they take 6.6.
**Fix:** a limit for each (`KEYCLOAK_MAX_HEAP` and the three others in `.env`), made for 8 GB. One that needs
more stops, and Docker starts it again, instead of answering errors without end. The estimates are now
measurements. OpenMRS took 1.2 GB more outside of its limit, and more each hour: the C library kept up to 8
blocks of memory for each core. `MALLOC_ARENA_MAX` leaves it two.
**Tests:** `test_no_java_application_can_take_the_memory_of_the_server`,
`test_the_dashboard_gives_the_same_memory_estimates_as_opm`; the four hours of ST-09.

---

### DEF-102 — A laboratory result is in the record twice after a lost answer  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/hl7_results.py`, `lab_results.py`, `routers/events.py`
**Symptom:** OpenMRS files a result, and the hub is cut off before it knows: a power cut, or an answer that
takes more than 15 s. The hub then sends it again, and the clinician sees two results. Results received by
HL7, those of OpenELIS and those of the AI pipelines. The power cut of S6.4 found it once in seven runs of
CI: `[16.9, 16.9]`.
**Root cause:** OpenMRS chooses the ids and keeps none of ours, so nothing tells it that it has the result.
**Fix:** `app/filing.py` first looks for the same patient, test, time, status and value. What it finds is this
result, unless the hub knows it as another one: two equal results stay two results.
**On an existing site:** such a pair has the same time and the same value. Void one of the two in OpenMRS.
**Tests:** `test_a_result_whose_answer_was_lost_is_not_filed_twice`, `test_a_lost_answer_shows_nothing_twice`,
`test_the_same_value_of_another_order_is_another_result`; e2e S6.4.

---

### DEF-103 — The database of Odoo is open to the whole network  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `infra/odoo/odoo.conf`, `compose/profiles/erp.yml`, `infra/nginx/nginx.conf.j2`; every version up
to `v0.7.0-alpha`, with the `erp` profile
**Symptom:** without an account, any computer of the network could copy or delete the database of Odoo: names,
birth dates and phone numbers of the patients, stock, password hashes.
**Root cause:** the pages of Odoo that manage its databases ask for a "master password" only. It was the public
default, written in `odoo.conf`. `opm init` made a strong one in `.env`, that Odoo never read. nginx passed
these pages on, and port 8069 was open too. So was 8082 (OpenELIS), in plain HTTP; Docker opens such ports even
when the firewall of the server closes them.
**Fix:** Odoo starts with `ODOO_MASTER_PASS` of `.env` (`infra/odoo/start.sh`). nginx answers 404 on these pages.
Ports 8069 and 8082 answer to the server only. `opm nginx` said "ok" and changed nothing when `git` had
replaced `nginx.conf` while the platform was running: it now restarts nginx. The demonstration guide, that told
to open port 8069 with the password `admin`, is removed: nothing in it worked any more.
**On an existing site:** upgrade. Until then, write a strong value after `admin_passwd =` in
`infra/odoo/odoo.conf`, then `make restart SVC=odoo`. The log of Odoo has a line for each request to
`/web/database/`: look for copies made by others before you upgrade, which erases this log.
**Tests:** `test_the_master_password_of_odoo_comes_from_env`, `test_only_nginx_is_open_to_other_computers`,
`test_reload_nginx_makes_nginx_read_the_new_file`;
e2e S4.27.

---

### DEF-104 — Odoo has the accounts and the data of its demonstration  *(FIXED 2026-12-31 — validated on a local stack)*

**Affected:** `infra/odoo/setup_oidc.py`; every version up to `v0.7.0-alpha`, with the `erp` profile
**Symptom:** the public accounts of Odoo's demonstration, `demo` and `portal`, are open on every site. The first
one reads and writes the contacts of the patients and the stock. The products of the demonstration are in the stock.
**Root cause:** the script creates the database with `demo: "false"`, and Odoo takes any text for a yes.
**Fix:** a new database has no demonstration data. On an existing site, `odoo-init` closes both accounts at the
next start.
**Limits:** the products, contacts and transfers of the demonstration stay on an existing site: nothing tells them
from real ones that were changed since. Archive them in Odoo (*Inventory → Products*). A module of Odoo installed
there later brings its demonstration data too.
**On an existing site:** upgrade. Until then, archive the users `demo` and `portal` in Odoo (*Settings → Users*).
**Tests:** `test_odoo_is_created_without_its_demonstration_data`,
`test_odoo_has_the_inventory_and_no_public_sign_up`; e2e S4.28.

---

### DEF-105 — A long queue of deliveries holds up the new patients, orders and results  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/delivery.py`, `app/worker.py`
**Symptom:** with 115 deliveries that OpenELIS refused, a new patient reached it after 100 s instead of 34. After a
long outage, or when an administrator asks to send everything again, the wait grows with the queue.
**Root cause:** a cycle tried the whole queue, one item after the other, before the next one could read what is new.
Seen in the four hours of ST-09.
**Fix:** 20 s for the queue in each cycle, the oldest first. While something waits, the next cycle comes at once.
**Tests:** `test_a_long_queue_does_not_hold_up_new_orders`,
`test_the_next_cycle_comes_at_once_when_the_queue_is_long`.

---

### DEF-106 — HL7 messages that nobody received are shown as sent  *(FIXED 2026-12-31)*

**Affected:** `services/hl7/routers/send.py`, the page "Test Send" of the HL7 gateway
**Symptom:** the messages of `POST /hl7/api/send/adt` and `/oru` were in the list as `sent`, and the page said
"Sent". They are only built. An order (`/orm`) was `sent` too when its receiver refused it or did not answer; and
the address of this receiver, `ORM_MLLP_HOST`, never reached the service.
**Fix:** `logged` for a message that is only built, `error` with the reason for an order that did not arrive.
`ORM_MLLP_HOST` and `ORM_MLLP_PORT` are in `.env.example`. The laboratory results (`ORU_MLLP_HOST`) were right.
**Tests:** `test_an_order_is_sent_only_when_the_receiver_has_it`, `test_send_logged_to_db`; e2e S7.3.

---

### DEF-107 — A result that is not saved to the PACS makes its analysis fail  *(FIXED 2026-12-31)*

**Affected:** `services/ai-controller/runner.py`, the rules with "Auto-Saveback"
**Symptom:** the PACS was not reachable for a moment, and the job was `FAILED`, although its result was complete and
already announced. With the type `all`, every job failed. With `report`, the default, nothing was ever saved.
**Root cause:** an error of the copy counted as an error of the analysis. `all` included `result.json`, which is
not an image. No file has the type `report`: that of a DICOM report is `structured_report`.
**Fix:** the job stays `COMPLETED`, and the file can be saved from its page. `report` means the DICOM report, `all`
means every image.
**Tests:** `test_a_failure_of_the_pacs_does_not_hold_the_result_back`.

---

### DEF-108 — An exam stopped in OpenMRS is still to be done in the RIS  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/worker.py`, `services/ris/bus_consumer.py`; since DEF-051 and DEF-052
**Symptom:** a clinician stops an imaging order in OpenMRS, and the exam stays in the worklist of the RIS. When they
change an order, to make it urgent for example, the exam is there twice. The laboratory has the same two problems.
**Root cause:** OpenMRS never changes an order: it ends it and records another one, which `replaces` it. The hub
sent the new active ones, and did not look at what they replace.
**Fix:**
- Imaging: the hub publishes `imaging_order.stopped`, and the RIS marks the order `CANCELLED`. It stays as it is when
  the exam is done or has a report.
- Laboratory: OpenELIS reads the new orders every two minutes. Before that, the hub takes the order back. After, it
  cannot: OpenELIS takes no cancellation. The audit log of the hub has an `order_not_stopped` row, with the test.
**Limits:**
- After `order_not_stopped`, someone must tell the laboratory. The hub has no way to show it in OpenELIS.
- An order that is deleted in OpenMRS, and not stopped, is not announced: OpenMRS no longer gives it.
- Orders stopped before this version stay in the worklist: cancel them in the RIS.
**Tests:** `test_order_routing.py` (from `test_the_ris_is_told_that_an_exam_is_stopped`), `test_bus_consumer.py` of the
RIS; e2e S2.8 and S3.14.

---

### DEF-109 — The RIS does not show the hospital number, and the times are in UTC  *(FIXED 2026-12-31)*

**Affected:** `services/ris/static/index.html`, `services/ris/routers/reports.py`; the times in the pages of 7 services
**Symptom:**
- The number of the patient was in no list of the RIS, nor in the report window, nor on the printed report: two
  patients of the same name could not be told apart.
- The report window showed every order as `PENDING`, done or cancelled ones too.
- "Sync from Orthanc" always failed.
- The pages showed the times in UTC without saying so. A printed report had its own time in local time, and the time
  of its signature in UTC.
**Root cause:** the page read fields, and called a route, that the API does not have.
**Fix:** the number, the birth date and the sex are beside the name, on the printed report too. Every page shows the
times in the time zone of the computer. The header of an addendum has its time, and says UTC: it is part of the text
that OpenMRS keeps. The button is gone: the patients come with the orders of OpenMRS.
**Limit:** without the `emr` profile, a patient can only be added to the RIS through its API (`POST /ris/api/patients`).
**Tests:** `tests/unit/ris/test_page.py` runs the page with the answers of the API;
`tests/unit/platform/test_page_times.py`.

---

### DEF-110 — The patient portal says things that are not true  *(FIXED 2026-12-31)*

**Affected:** `services/patient-portal/`, `services/integration-hub/app/routers/context.py`
**Symptom:**
- A patient asks for an appointment and reads "we'll be in touch shortly". The request stays in the database of the
  portal: no page and no route shows it to the staff.
- "Upcoming Appointments" always says "could not load": OpenMRS refuses the filter `status=planned`. "My Appointments"
  lists the records of past visits, not appointments.
- "Outstanding Balance $0.00", and "No billing records found", for everybody: nothing reads the bills.
**Fix:** the appointments come from the appointment book of OpenMRS, through the hub (`GET
/api/context/patients/{id}/appointments`, one audit row for each read), without the comments of the staff. The form
of the requests and everything about bills are gone. The page says to call the hospital.
**On an existing site:** the requests already sent are kept. The [upgrade guide](../upgrading-to-0.8.md) says how to
read them: these patients are waiting for a call.
**Tests:** `test_patient_context.py`, `test_main.py` and `test_upstream_failures.py` of the portal; e2e S9.9.

### DEF-111 — A patient corrected in OpenMRS keeps the old name everywhere else  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/worker.py`, `delivery.py`, `services/{openelis,odoo}.py`, `bus_consumer.py`;
`services/mpi/bus_consumer.py`, `services/ris/bus_consumer.py`
**Symptom:** a name, a birth date or a sex changed in OpenMRS stayed as it was in the MPI, OpenELIS, Odoo and the RIS,
for example a patient admitted under a provisional name and identified later.
**Cause:** the hub sent each patient once, and every receiver left a record that it already had as it was.
**Fix:** the hub keeps a digest of what it sent, and compares. OpenMRS does not change the date of a patient when only
the name changes, so the hub also reads one page of all the patients at each cycle, over and over, and the patient of
each order before the order. What changed goes to OpenELIS, through the requests of its patient page (an update by FHIR
erases what only the laboratory knows), to Odoo, and to the MPI and the RIS with the new event `patient.corrected`. What
OpenMRS does not know erases nothing. A patient changed in the MPI, and unknown to OpenMRS, is corrected in OpenELIS too.
**On an existing site:** after the upgrade, the hub compares every patient once, and corrects the four applications.
**To know:**
- The RIS and Odoo know a patient by the hospital number only. When this number changes, or goes to another patient,
  they are not corrected, and show the name of the first one: the audit log of the hub says `patient_number_changed` or
  `patient_number_reused`. For the numbers that moved before 0.8, the hub asks the MPI who had each number first.
- A field that the patient page of OpenELIS refuses (a telephone number with a comma) stops the correction: the audit
  log says to save the patient there once.

**Tests:** `test_patient_corrections.py`, `test_bus_consumer_patient_synced.py`, `test_bus_consumer.py` of the MPI and
of the RIS; e2e S1.11.

### DEF-112 — The patients of an OpenMRS that is already in use are not all sent  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/worker.py`
**Symptom:** the hub read the 100 patients changed last. When it was connected to an OpenMRS that has more, or when more
than 100 changed while it was stopped, the others were not in the MPI nor in Odoo until someone changed their record.
**Fix:** the reading of all the patients, page by page, of DEF-111.
**Tests:** `test_patient_corrections.py`.

### DEF-113 — In OpenELIS, the person to contact takes the place of the patient  *(FIXED 2026-12-31)*

**Affected:** `infra/openelis/init/30-patient-contact.sql` (new), `compose/profiles/laboratory.yml`
**Symptom:** a technician fills in only the "emergency contact" of a patient sent by the hub: the patient takes the
name and the phone number of this contact, on the screens of the laboratory and in the FHIR store. In the other
direction, a name corrected on the patient page comes back to the old one, without a message.
**Cause:** when OpenELIS creates a patient that it receives by FHIR, it stores the patient and the contact as one record.
All the patients sent by the hub are concerned (572 of 572 on the trial installation).
**Fix:** a trigger in the database of OpenELIS gives each contact a record of its own. `openelis-init` puts it in place,
and separates the patients already there.
**On an existing site:** the hub gives the patient the name of OpenMRS again (DEF-111).
**Tests:** `test_env_wiring.py`; e2e S2.9.

### DEF-114 — In OpenELIS, the day and the month of a birth date are exchanged  *(FIXED 2026-12-31)*

**Affected:** `infra/openelis/DateUtil.java` (new), `infra/openelis/Catalina/localhost/OpenELIS-Global.xml`
**Symptom:** a patient born on 5 March in OpenMRS is born on 3 May in the database of OpenELIS and in its FHIR store, for
every day from 1 to 12. The pages exchange them a second time and show the right date, until someone enters an order or
saves the patient: the page then shows the wrong one, and the next time the right one again.
**Cause:** a defect of OpenELIS with dates in the European order, corrected in its version 3.2.3.0: it reads the date in
the American order first. Our tests did not see it: their patients were born on 05-05.
**Fix:** the correction of OpenELIS, in the version that we use (3.2.1.4), by replacing one class.
**On an existing site:** the hub gives OpenELIS the dates of OpenMRS (DEF-111), and those of the MPI for the patients
that OpenMRS does not have.
**To know:** in OpenELIS itself, the import of an order always writes the day first. A site set up with American dates
(`en-US`) is not protected there.
**Tests:** `test_public_address.py`, `test_patient_corrections.py`; e2e S1.10, S1.11, S2.7 and S2.9. Their patients are
now born on 5 March.

### DEF-115 — A patient or a result that OpenELIS saves while its FHIR store is down never reaches OpenMRS  *(FIXED 2026-12-31)*

**Affected:** `infra/openelis/FhirPersistanceServiceImpl.java` (new), `services/integration-hub/app/services/openelis.py`
**Symptom:** the full CI failed once: a patient registered one second before a power cut was missing in the FHIR store
of OpenELIS, for good. The laboratory gets no order for such a patient. A validated result is lost in the same way: it is
on the pages of OpenELIS, it never reaches OpenMRS, and nobody is told.
**Cause:** OpenELIS answers, then writes in its FHIR store, once, in another thread. When the store, or nginx on the way
to it, is starting again at that moment, the error is one line in its log. For a result, it also reads the order in the
store before it writes. The hub took the answer for a success.
**Fix:** in OpenELIS, what the store has to receive waits in the table `clinlims.fhir_waiting`, in order, until the store
has it. nginx says after 5 seconds that the store does not answer: it took a minute, with one of the 20 connections of
OpenELIS to its database for each result. The hub counts a patient as sent when the store has the record. When it tries again, it looks for the patient on
the pages of OpenELIS first: it could create a second record.
**On an existing site:** the hub repairs the patients when it compares them. For the results lost in the past, see the
[upgrade guide](../upgrading-to-0.8.md).
**To know:**
- A result validated in the very second of a power cut can still be missing in the store.
- If the store is down when the laboratory merges two patients, the merged record stays active in it: merge them when
  the store is up again.
- What the store refuses stays in the table, with the reason in the column `refused`.

**Tests:** `test_openelis_patient_link.py`, `test_order_routing.py`, `test_public_address.py`; e2e S2.7, S6.4 and S6.5.

> DEF-116 to DEF-123 come from two independent reviews of the merges, the HL7 messages, the radiology and the
> patient portal, after the release of `v0.8.0-beta`, which has them.

### DEF-116 — An imaging report goes to the patient who has the hospital number now  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/routers/{events,context}.py`, `services/ris/routers/reports.py`
**Symptom:** a patient is registered with the number of somebody else by mistake, and an X-ray is ordered. The number
is corrected and goes to its right owner before the report is final. The report was then filed in the record of the
second patient, who also saw it in the patient portal. When nobody had the number any more, the report was lost.
**Cause:** the RIS keeps the number of the day of the order, and the hub looked for the patient with it.
**Fix:** the report goes to the patient of the OpenMRS order. For an exam that has no such order, the name and the birth
date are compared too (`openhis_sdk.identity`): when they are those of another person, the report waits, and the audit
log says why. When the order was deleted in OpenMRS, they must be the same.
**To know:** the exams made under the former number are not in the patient portal of the first patient. They are in the
RIS, and their reports in OpenMRS.
**Tests:** `test_report_final.py`, `test_patient_context.py`, `test_identity.py`, `test_bus_consumer.py` of the RIS; e2e S3.15.

### DEF-117 — An HL7 message can go to the wrong patient  *(FIXED 2026-12-31)*

**Affected:** `services/hl7/{parser,handlers}.py`, `services/integration-hub/app/hl7_results.py`
**Symptom:** PID-3 may have several numbers. The first one was used, whatever its type: a visit number could be the
hospital number of somebody else, who then got the result, the visit or the new name. Nothing else was compared.
**Fix:** the number is the one of type `MR`, else `PI`, else the only one, a visit (`VN`) or an account (`AN`) excepted:
otherwise the answer is `AR`, with the reason. When both the name and the birth date are those of another person, an
admission, an update or a discharge is refused (`AR`), and a result waits in the hub, with the reason in its audit log.
The same when the names have nothing in common and the message has no birth date, or only its year. One typing error
does not stop a message, nor does a spelling ("Ben Ali Mohammed", "BENALI Mohamed").
**To know:**
- An update (A08) that changes both the name and the birth date is refused, unless the patient is registered as
  `UNKNOWN` or `INCONNU`: correct the patient in OpenMRS, or send the two changes one after the other.
- A name in Arabic letters and one in Latin letters are not compared: the birth date decides.
- A message with the number of a relative who has the same name is not detected.
**Tests:** `test_adt_openmrs.py`, `test_hl7_results.py`; e2e S7.9 and S7.10.

### DEF-118 — In the RIS, a report can be saved on the exam of another patient  *(FIXED 2026-12-31)*

**Affected:** `services/ris/static/index.html`
**Symptom:** the radiologist opens an exam, closes it and opens the next one, while the server is slow. The answer about
the first patient came last: the page showed this patient, and "Finalize" signed the text on the exam of the second one.
After a slow save, the text about the second patient replaced the report of the first one.
**Fix:** the page ignores an answer about an exam that is no longer the one on the screen.
**Tests:** `test_page.py`.

### DEF-119 — An HL7 comment or a test without a result is left out without a word  *(FIXED 2026-12-31)*

**Affected:** `services/hl7/handlers.py`, `services/integration-hub/app/hl7_results.py`
**Symptom:** the laboratory sends 7.9 with the comment "GROSSLY HEMOLYZED - RESULT INVALID" (`NTE`), or a cancelled test
(`OBR` alone). The answer was a plain `AA`. OpenMRS had 7.9 without the comment, and nothing about the cancelled test.
**Fix:** the answer, the page of the HL7 gateway and the audit log of the hub say what is not in OpenMRS.
**To know:** the comment itself does not reach the clinician: OpenMRS drops it, and none of its pages has a place for it.
A laboratory must send an invalid result with the status `X` or `W` in `OBX-11`: the hub then does not file it.
**Tests:** `test_inbound_ack.py`, `test_hl7_results.py`; e2e S7.9.

### DEF-120 — The recommendation of the radiologist does not reach OpenMRS  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/translators/diagnostic_report.py`
**Symptom:** "URGENT: biopsy within 7 days", in the field "Recommendation" of the RIS, was missing in OpenMRS. A report
with findings and no impression was empty there. The audit log said `ok`.
**Fix:** the conclusion in OpenMRS has the recommendation, before the addenda. Without an impression, it has the findings.
**To know:** the reports that are already in OpenMRS stay as they are, until an addendum sends them again.
**Tests:** `test_report_final.py`; e2e S3.15.

### DEF-121 — A result validated after a merge in OpenMRS never reaches it  *(FIXED 2026-12-31)*

**Affected:** `services/integration-hub/app/lab_results.py`
**Symptom:** OpenMRS merges two records of one patient while a test of the one that goes is at the laboratory. The result
was refused for a week, then given up. The same for the one sent by HL7 to another software.
**Cause:** OpenELIS knows the record that is gone.
**Fix:** the result goes to the record that has the hospital number now, when OpenMRS says that it is the one that was
kept. After several merges in a row, the name or the birth date must be the same. A result corrected after the merge
replaces the copy that OpenMRS made of the first one.
**To know:** the patient portal does not show the laboratory reports of the record that is gone. They are in OpenMRS.
**Tests:** `test_result_routing.py`; e2e S2.10.

### DEF-122 — The old number of a merged patient leads nowhere in the MPI  *(FIXED 2026-12-31)*

**Affected:** `services/mpi/routers/{patients,fhir}.py`
**Symptom:** after a merge, a search with the number of the old card found nothing: the patient looked like a new one.
**Fix:** the page, `/api/patients/lookup` and the FHIR search give the record that was kept.
**Tests:** `test_patients.py`.

### DEF-123 — After a merge in OpenMRS, the imaging reports are missing  *(FIXED 2027-01-01)*

**Affected:** `services/integration-hub/app/worker.py`
**Symptom:** a patient has two records in OpenMRS, and an imaging report in one of them. After the merge, the record that
is kept has the orders and the laboratory values of both, but not the report: it stays in the record that is gone, where
nobody looks.
**Cause:** the merge of OpenMRS does not know the reports of its FHIR module.
**Fix:** when the hub sees that a patient has got the hospital number of a merged one, it files the reports again, for the
right patient. The audit log says `patient_merged`. The merges of the past are followed too, as the hub goes through its
list of patients.
**To know:** the MPI, the RIS, OpenELIS and Odoo keep both records after a merge in OpenMRS. The MPI and OpenELIS have a
page to merge them.
**Tests:** `test_merged_reports.py`; e2e S3.16.

### DEF-124 — A result sent by HL7 can have no laboratory number  *(FIXED 2027-01-01)*

**Affected:** `services/integration-hub/app/lab_results.py`
**Symptom:** the full CI failed once, in S2.7 with the FHIR store of OpenELIS stopped: the result sent to the other software
of the site had no `SPM` segment, so neither the number of the laboratory nor the type of the sample. It is sent once.
**Cause:** OpenELIS writes each step (sample, result, validation) in its store from a thread of its own. On a slow machine, or
when the store starts again, the report can be there before its sample. Seen with OpenELIS limited to 0.4 processor. The store
then never links them: a search of the report with `_include` does not return the sample, even when it has both.
**Fix:** the hub reads the report, then its results, its patient and its sample by their ids. While the store does not have the
sample that the report names, it answers "not yet", and the gateway tries again every 15 seconds. After 10 minutes, the result
goes without it.
**To know:** OpenELIS reads its database when it prepares each step, so a late step normally has the latest state. Only a result
prepared before its validation and written after it would go back to "not validated" in the store. The writing would have to take
longer than the laboratory does between the two: never seen, even with 0.4 processor and a validation that follows at once.
**Tests:** `test_lab_results_context.py`; e2e S2.7 and S2.11.

### DEF-125 — Any program of the platform can take the server through the Docker socket proxy  *(FIXED 2027-01-01)*

**Affected:** `compose/profiles/imaging.yml`, on the sites with the `imaging` profile, since 0.6
**Symptom:** from the container of the RIS, one HTTP call to `docker-socket-proxy:2375` created a container with a folder
of the server in it. It could have been the whole disk. OpenMRS, OpenELIS, Odoo, Orthanc and the images of the AI pipelines
could do the same: a flaw in one of them was enough to read and change everything, backups and passwords included.
**Cause:** the AI controller starts the pipelines through this proxy, which filters the kind of request and not its content.
It was on the network that all the services share.
**Fix:** the proxy has a network of its own, `docker-api`, with the AI controller only.
**To know:** a flaw in the AI controller itself would still give the server. Nothing outside the server could call the proxy.
**Until the upgrade:** stop the container `openhis-docker-socket-proxy-1`. The AI analyses then fail; the rest works.
**Tests:** `test_env_wiring.py`; e2e S4.29.

### DEF-126 — An AI image can read and change the images and the results of every patient  *(FIXED 2027-01-01)*

**Affected:** `services/ai-controller/runner.py`, `compose/profiles/imaging.yml`, on the sites with the `imaging` profile
**Symptom:** on a trial site, a container started like a pipeline listed the patients of Orthanc, read the reports in the FHIR
store of OpenELIS, and wrote in it. A result written there goes to the record of the patient in OpenMRS.
**Cause:** the pipelines were in the network of the services, where Orthanc and this store ask for no password: nginx is their
only guard, and it is not on this path. A pipeline does not need any network: it reads files and writes others.
**Fix:** a pipeline has no network. A site whose pipeline calls another computer chooses with `POC_NETWORK`.
**To know:** a pipeline still sees the files of the other analyses that are in progress, and the results of the past ones.
**Until the upgrade:** only allow images that you trust in `POC_ALLOWED_IMAGES`. The two supplied ones call nobody.
**Tests:** `test_runner_limits.py`, `test_env_wiring.py`; e2e S3.12.

### DEF-127 — The MPI does not know that two patients were merged in OpenMRS  *(FIXED 2027-01-01)*

**Affected:** `services/integration-hub/app/worker.py`, `services/mpi/bus_consumer.py`
**Symptom:** after a merge in OpenMRS, the MPI still has two patients. Nothing says so, and the search for duplicates only finds
them when their names look alike.
**Cause:** the hub saw the merge, to move the imaging reports (DEF-123), and told nobody else.
**Fix:** it publishes `patient.merge_seen`, and the MPI puts the pair in its review queue, with "OpenMRS asks to merge them".
As for HL7 (DEF-021), nothing is merged before an administrator confirms.
**To know:** merges made before the upgrade are proposed too, when the hub reads the patient that was kept.
**Tests:** `test_merged_reports.py`, `test_bus_consumer.py` of the MPI; e2e S1.12.

---

### DEF-128 — A patient whose name is not French never reaches the laboratory  *(FIXED 2027-01-02)*

**Affected:** `compose/profiles/laboratory.yml`, `infra/openelis/before-start/`
**Symptom:** a patient named `José Íñiguez`, `João Conceição`, `Nguyễn Thị Ánh` or `مريم بن علي` is in the MPI, the RIS and Odoo,
but not in OpenELIS: neither are their orders. Found on a site left running for eight hours, where the hub tried four
patients again and again.
**Cause:** OpenELIS has the list of the letters that it accepts in a name (`firstNameCharset`, `lastNameCharset`), and it is the
one of French, without digits. The hub did write the refusal in its audit log, and retried for a week.
**Fix:** `openelis-before-start` replaces this list before OpenELIS starts, which is when it reads it: every letter of every
script, digits (`Unknown 2`) and `. , ' ’ ( ) / -`. A list that the site has changed itself stays as it is.
**Existing sites:** the patients refused during the last week go by themselves, at the next try. For the older ones, call
`POST /integration-hub/api/atomfeed/trigger` once: it tries them all at once.
**Tests:** `test_env_wiring.py`; e2e S1.13; the laboratory scenario (S2) played with a patient named in Arabic.

---

### DEF-129 — After a merge in OpenMRS, results are missing on the patient portal  *(FIXED 2027-01-02)*

**Affected:** `services/integration-hub/app/routers/context.py`, `worker.py`, `services/openelis.py`, `services/ris.py`
**Symptom:** two records of one patient are merged in OpenMRS. The laboratory tab of the portal only shows what was filed under
the record that was kept, and nothing says that the rest is missing. Same in the imaging tab for the exams of a number that was
corrected, or removed from the record after the merge. Same for the oldest reports of a patient who has more than 200.
**Cause:** OpenELIS still has two patients. The hub read the one of the record that was kept. The RIS keeps the number of the day
of the exam, and the hub only asked for the numbers of today. It read one page of reports.
**Fix:** the hub reads the reports of every record merged into this one, directly or step by step. OpenMRS only says "merged with
patient #8", an internal number: the hub notes who has each of them (`hub:internal-numbers`), and where each record went
(`hub:merged-records`). It looks for a merge when a patient has the number of somebody else, and after each review of all the
patients, for those that OpenMRS no longer lists: a number can be changed just before a merge, or removed after it. It asks
OpenMRS again each time it reads them: a merge can be undone. For the RIS, it also asks for the previous numbers of the patient.
**When it is not certain**, the tab says that it could not load, and the audit log has the reason: a record went into one that
the hub has not seen yet, or the laboratory merged it into the one of somebody else. The pair waits too: the MPI is not told of it.
**To know:** an exam that OpenMRS did not order, under a previous number, is shown if the RIS has the same name and the same full
birth date; else it is left out, with a warning in the log of the hub. 1 January does not count as a full birth date: OpenMRS
writes it when only the year is known. Its report is still in the RIS. Two records registered and merged one into the other, then
into a third one, all while the hub was stopped: the portal does not load for this patient, and the MPI is not told. The report of an exam without an
order, done under a number that somebody else had first, stays in the record that is gone: nothing proves whose it is.
**Tests:** `test_merged_reports.py`; e2e S9.12.

---

### DEF-130 — An AI image can read and change the files of the other analyses  *(FIXED 2027-01-02)*

**Affected:** `services/ai-controller/runner.py`
**Symptom:** the container of an analysis has the files of all of them in `/data/jobs`: the images of the running ones, and the
results of every patient. An image with an error, or a bad intention, can write the result of somebody else.
**Cause:** Docker gave it the whole volume `ai-jobs`.
**Fix:** it has the folder of its own job, at the same place. This needs Docker 26 (March 2024): an older one still gives the
whole volume, and the log of the AI controller says so at each analysis.
**Tests:** `test_runner_limits.py`; e2e S3.12.

### DEF-131 — The logs have the names and the numbers of the patients  *(FIXED 2027-01-02)*

**Affected:** `libs/openhis_sdk` (logging), `infra/nginx/nginx.conf.j2`, `infra/openmrs/start.sh`, `infra/openelis/server.xml`,
messages of the MPI, the hub and the admin service
**Symptom:** the log of nginx, of each service, of OpenMRS and of OpenELIS says who was searched. The hub also wrote the full name
and the number of each patient sent to Odoo. Anyone who gets a log to help with a problem gets them too, and our template for a
problem asks to paste one on a public page.
**Cause:** a search puts the name, the number or the birth date in the address of the request, and every program writes the
addresses. In OpenMRS and OpenELIS, Tomcat also wrote them in files that nothing deleted, and that could fill the disk.
**Fix:** what follows the `?` of an address is no longer written, nor the page that asks, in the log of nginx. Tomcat keeps no
such file. Our messages have the id of the record, never the name or the hospital number.
**To know:** when nginx cannot reach an application, its error line still has the full address. So does a page that OpenMRS or
OpenELIS answers with an error, in their own logs. Read a log before you send it. The older logs go when the containers are
created again, at the upgrade.
**Tests:** `test_logging.py`, `test_openmrs_start.py`, `test_public_address.py`; e2e S4.31.

### DEF-132 — The dashboard says that all is well when an application is down, and nobody is told  *(FIXED 2027-01-02)*

**Affected:** `services/admin`, `compose/profiles/*.yml`
**Symptom:** the admin page has four services: itself, the MPI, the hub and the HL7 gateway. With OpenMRS, OpenELIS, Odoo or the
imaging stopped, it says "4 online, 0 offline". And it only checks when somebody looks at it.
**Cause:** the other services were to be registered by `opm enable`, which never did it.
**Fix:** each profile names its services and their health address (`x-openhis.health`). The admin service takes those of the
active profiles at its start, and checks all of them each minute. When one is down for 5 minutes, and when it is back, the
audit log has a row (`service-down`, `service-up`), and the address in `OPENHIS_ALERT_WEBHOOK` gets a message.
**To know:** nobody is told when the whole server is down, or its access to the Internet: for this, have another computer open
`<address of the site>/health`. The databases are not on the dashboard: when one stops, its application is
shown as down.
**Tests:** `test_admin_alerts.py`; e2e S5.17.

### DEF-133 — A backup without one of the databases ends like a good one  *(FIXED 2027-01-02)*

**Affected:** `scripts/backup.sh`, `scripts/restore.sh`
**Symptom:** when a database is stopped, or keeps restarting, `make backup` leaves it out. It says so in the middle of its
messages, then ends with "Backup finished" and no error: a job that runs each night, or somebody who follows the upgrade guide,
believes that the patients are copied. Seen on a site with everything stopped: none of the databases was in the backup.
**Cause:** a stopped database was skipped with a warning. That of Odoo was also taken for one that does not exist yet when it
could not be asked.
**Fix:** the backup checks the databases of the active profiles first, and stops with an error before it copies anything.
`--cold` copies a stack that is stopped. `make restore` names each database that the backup does not have: those made by an
older version can lack one.
**To know:** look at the backups made until now: `db/` must have a file for each application, `openmrs`, `openelis`, `odoo`
and `postgres`, according to the profiles of the site.
**Tests:** `test_backup_scripts.py`.

### DEF-134 — Nobody can sign in to OpenMRS after its database was away at the wrong moment  *(FIXED 2027-01-02)*

**Affected:** `compose/profiles/emr.yml`, `infra/openmrs/healthcheck.sh`
**Symptom:** the REST API of OpenMRS, which its pages use, answers 500 to everything until somebody restarts the container. FHIR
still works, and Docker says "healthy". Seen on the trial site after an upgrade to 0.8.3: `make up-build` had replaced the
database while OpenMRS was running.
**Cause:** Java prepares each class at its first use, once. `RestConstants` reads a setting in the database at that moment: when
it fails, the class is lost until the next start. It only happens when nobody has used OpenMRS since its start. The health
check did not look at this API.
**Fix:** the health check calls it, which also prepares the class a few seconds after the start. When the class is lost, it
ends the container, and Docker starts it again, as for OpenELIS (DEF-092). Tried on the trial site: back after 33 seconds.
**Tests:** `test_env_wiring.py::test_an_openmrs_without_its_rest_api_is_started_again`.

### DEF-135 — In Odoo, the history of a record, printing and the import of a file do not work  *(FIXED 2027-01-02)*

**Affected:** `infra/nginx/nginx.conf.j2`, `compose/profiles/erp.yml`
**Symptom:** on the address of the site, an Odoo page shows an error instead of the messages of a contact or of a delivery, a
delivery slip is a page of the portal instead of a PDF file, and the import of a list of products fails. Nobody had reported
it: the scenarios only signed in. Found while preparing the change to Odoo 19.
**Cause:** nginx only gave `/web`, `/auth_oauth/` and `/longpolling/` to Odoo. Its pages also call `/mail`, `/report`,
`/base_import`, `/bus` and others: nginx answered with the portal. `/longpolling` no longer exists since Odoo 16: the live
messages go through `/websocket`.
**Fix:** these addresses go to Odoo, with those of Purchase, Invoicing, Sales and Calendar, which an administrator can install.
`/xmlrpc` and `/jsonrpc` are not in the list: programs of the platform call Odoo inside the network.
**Tests:** `test_env_wiring.py::test_nginx_gives_odoo_all_that_its_pages_call`; S4.32.

### DEF-136 — A file of more than 1 MB is refused  *(FIXED 2027-01-02)*

**Affected:** `infra/nginx/nginx.conf.j2`
**Symptom:** error 413 when somebody adds an X-ray in Orthanc Explorer, a photo or a scanned letter in OpenMRS, a file in
OpenELIS or Odoo, as soon as it is above 1 MB. The devices that send their images to Orthanc by DICOM do not go through nginx:
they were not affected.
**Cause:** 1 MB is the limit of nginx when nothing is said. Only the FHIR store of OpenELIS had another one.
**Fix:** 50 MB for OpenMRS, OpenELIS and Odoo, 2 GB for Orthanc. nginx applies the limit to its access check too, which had to
be changed as well: the scenario showed it, not the unit test. The services of the platform keep 1 MB.
**Tests:** `test_env_wiring.py::test_nginx_lets_the_files_of_the_applications_in`; S3.17, S4.32.

### DEF-137 — An image deleted from Orthanc holds the AI analyses of the next ones for five minutes  *(FIXED 2027-01-02)*

**Affected:** `infra/orthanc/plugin.py`
**Symptom:** a study is sent by mistake, then deleted, while the AI controller is stopped or has others to read: for each of its
images, nothing else is announced to the AI controller for five minutes. With 200 images, no analysis for 16 hours.
**Cause:** Orthanc announces the images one after the other, and waits for the answer of the AI controller, which cannot read a
deleted image. It gave up after 30 tries, one every ten seconds (DEF-095).
**Fix:** after a refusal, the plugin looks if Orthanc still has the image, and goes on when it does not.
**Tests:** `test_plugin_announce.py::test_an_image_deleted_since_does_not_hold_the_next_ones`. Found by S3.17, which deletes its
image; S3.6 had accepted an analysis of the day before, and now wants that of its own image.

---

## Test Adaptations Applied

The following tests were **adapted** (not defects in service logic) to match the
current system behaviour after admin v2.0 and related changes:

| Test | Reason for adaptation |
|---|---|
| `test_admin_audit.py::test_audit_log_records_login` | Admin v2.0 removed local login; renamed to `test_audit_log_endpoint_returns_list` to verify the endpoint works |
| `test_admin_profiles.py::test_profiles_active_returns_list` | `GET /api/profiles/active` now returns `{"profiles": [...]}` not a bare list |
| `test_admin_registry.py::test_registry_list_empty_after_seed` | `GET /api/registry` now returns `{"services": [...], "online": n, ...}` |
| `test_admin_registry.py::test_registry_register_service` | `POST /api/registry` returns `{"registered": name}` not `{"name": ...}` |
| `test_admin_registry.py::test_registry_deregister_service` | List access updated to `resp.json()["services"]` |
| `test_hub_health.py::test_health_status_ok_when_all_upstreams_up` | Added Keycloak token mock (see DEF-001) |
| `test_main.py` (patient-portal) `_fhir_side_effect` | Removed stale `auth` positional arg — `_fhir_get(url, params=None)` no longer takes `auth` |
| `test_lab_result_flow.py` (all 4 adapter-call tests) | Added Keycloak token mock in each `respx.mock` block (DEF-001 pattern); extracted `_mock_keycloak_token()` helper |

## Auth-enforcement Tests Skipped in Unit Mode

Three tests are skipped when `DEV_MODE=true` (always true in unit test runs):

- `test_admin_audit.py::test_audit_requires_auth`
- `test_admin_profiles.py::test_profiles_enable_requires_auth`
- `test_admin_registry.py::test_registry_requires_auth`

These tests verify that endpoints return 401/403 without a valid token. Since
`DEV_MODE=true` bypasses all JWT validation, they cannot be meaningfully run in the
unit test environment. They should be re-implemented as integration tests against a
real Keycloak instance.

---

---

## Obsolete Tests / Dead Test Infrastructure

These items tested behaviour that was removed when admin migrated from local-auth to
Keycloak-only (v2.0, commit `fb4e693 single auth`).

### OBS-001 — Dead env vars in admin conftest

`ADMIN_USER`, `ADMIN_PASS`, and `REQUIRE_JWT` were set in
`tests/unit/admin/conftest.py` but are not read by any admin v2.0 code.
They are vestiges of a local username/password auth system that was removed.
**Action taken:** removed from conftest.

### OBS-002 — `test_audit_log_records_login` (original intent)

The original test asserted that a local admin login produced an audit log entry.
Local admin login was removed in v2.0; the test could never pass.
**Action taken:** renamed to `test_audit_log_endpoint_returns_list` — tests that the
endpoint is reachable and returns a list, which is the only meaningful assertion left.

### OBS-003 — `REQUIRE_JWT = "false"` in MPI conftest

`tests/unit/mpi/conftest.py` set `REQUIRE_JWT=false`, which was a bypass flag for the
old local JWT implementation. The MPI service no longer reads it; auth bypass is now
controlled by `DEV_MODE=true` set in the root `tests/conftest.py`.
**Action taken:** removed from MPI conftest.

---

## Coverage Gaps (untested service code)

The following admin routers have **zero unit test coverage**:

| Router | Prefix | Notes |
|---|---|---|
| `routers/config.py` | `/api/config` | Service config key/value store |
| `routers/announcements.py` | `/api/announcements` | Broadcast announcements |
| `routers/events.py` | `/api/events` | Redis event stream proxy |
| `routers/identity.py` | `/api/identity` | User management (create/patch/delete/get) via Keycloak |
| `routers/platform.py` | `/api/platform` | Platform-level operations |

These are not obsolete — the code is live and used by the SPA frontend — but there
are no tests at all. Recommend adding a test file `test_admin_identity.py` and
`test_admin_events.py` as a minimum.

**Resolution applied 2026-04-19:**
- `tests/unit/admin/test_admin_identity.py` — 9 tests covering POST/PATCH/
  DELETE/GET for `/api/identity/users*`, including the 503-when-Keycloak-
  unreachable path and the 404-for-unknown-user path. Uses `AsyncMock` on
  `keycloak_client` and `provisioning` so the router logic is tested in
  isolation.
- `tests/unit/admin/test_admin_events.py` — 3 tests covering
  `/api/events/recent` (graceful empty-list when `REDIS_URL` is unset,
  `limit` validation) and `/api/events/stream` (route is mounted with
  `text/event-stream` content-type).

Remaining zero-coverage routers: `config.py`, `announcements.py`,
`platform.py`.

---

## Infrastructure Fixes Applied

| Fix | File(s) |
|---|---|
| Off-by-one `sys.path` in all 9 service conftest files | `tests/unit/*/conftest.py` |
| Off-by-one `SERVICE` path in simulator test file | `tests/unit/simulator/test_dicom_validation.py` |
| Root conftest setting `DEV_MODE` and stub Keycloak env vars | `tests/conftest.py` (new) |
| `openhis_sdk.auth` DEV_MODE claims extended to all roles | `libs/openhis_sdk/src/openhis_sdk/auth.py` |
| Analytics lifespan: `collect_task` not awaited on shutdown | `services/analytics/main.py` |
| Admin `auth_headers` fixture calling non-existent `/api/auth/login` | `tests/unit/admin/conftest.py` |
| Admin conftest missing `seed_base_services()` call | `tests/unit/admin/conftest.py` |
| Patient-portal `svc_token` cache not pre-populated | `tests/unit/patient-portal/conftest.py` |
| Integration-hub conftest missing `ODOO_ADMIN_PASS` env var | `tests/unit/integration-hub/conftest.py` |
| Missing pip packages: `respx`, `pydicom`, `docker`, `numpy`, `psycopg2-binary` | venv |
