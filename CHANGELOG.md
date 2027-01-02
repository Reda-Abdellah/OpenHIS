# Changelog

All notable changes to OpenHIS are documented here.
This project follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

### Security
- Odoo 19 instead of 17, which gets no correction since September 2026. **Existing sites with the `erp` profile** convert its database once, with `make upgrade-odoo`: see [the upgrade guide](docs/upgrading-to-0.9.md). The stock, the lots, the orders, the invoices and the accounts stay. Odoo 17 cannot read the database afterwards: make the backup

### Changed
- The address of Odoo is `/odoo`. The links to `/web` still work, those to `/odoo/web/…` do not
- The sign-in of Odoo is a module of ours, `infra/odoo/addons/openhis_auth`, and no longer a copy of two files of Odoo: its corrections reach us

### Fixed
- DEF-135: in Odoo, the history of a contact or of a delivery, the printing of a delivery slip and the import of a list of products did not work on the address of the site
- DEF-136: a file of more than 1 MB was refused: an X-ray added in Orthanc Explorer, a photo or a scanned letter in OpenMRS, a file in OpenELIS or Odoo. The limit is now 50 MB, and 2 GB for Orthanc. The devices that send by DICOM were not affected
- DEF-137: after the deletion of a study from Orthanc, the AI analyses of the next images could wait for five minutes for each deleted image

---

## [0.8.3-beta] — 2027-01-02

Seven corrections, and two components that still get security updates. **With the `laboratory` profile, upgrade soon if your
patients have names with letters that French does not have:** the laboratory never received them, nor their orders
(DEF-128). Follow the
[upgrade guide](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.8.3-beta/docs/upgrading-to-0.8.md#from-082-beta): a few
minutes, and no setting to change. **With the `emr` profile, make the backup:** the database of OpenMRS changes version, and
there is no other way back.

- **The laboratory** takes the names of every country.
- **The patient portal** shows everything after the merge of two patients in OpenMRS.
- **The dashboard** has every application, and no longer the four first ones only. It can tell you when one is down, or the disk
  almost full.
- **OpenMRS** starts again by itself when nobody can sign in to it any more.
- **The logs** no longer say which patient was searched.
- **The backup** no longer leaves out a database that is stopped, without an error. Look at those you keep.
- **AI images** have the files of their own analysis only (Docker 26 or later).

"Beta" and the known limits are those of 0.8.0-beta, below. Two more: the RIS, OpenELIS and Odoo keep both records after a
merge made in OpenMRS. Version 17 of Odoo no longer gets corrections from its publisher since the autumn of 2026: keep the
platform inside the network of the hospital.

### Security
- nginx 1.30 instead of 1.28, which gets no correction since April 2026: more than thirty vulnerabilities were corrected since, and nginx is what every browser of the hospital talks to
- Keycloak keeps a log of the sign-ins, the refused ones too, and of the changes to the accounts, on new sites. **Existing sites** turn it on with [one command](docs/upgrading-to-0.8.md#the-log-of-the-sign-ins)
- DEF-130: an AI image only has the files of its own analysis. It could read those of all the others, and change their results. **Docker 26 or later is needed** for this (`docker --version`); with an older one, the analyses still run as before, and the log of the AI controller says so
- DEF-131: the logs no longer say which patient was searched, or sent to Odoo: name, birth date and hospital number were in those of nginx, of the services, of OpenMRS and of OpenELIS. Two of these files also grew for ever

### Added
- A message when a service is down for 5 minutes or the disk almost full (less than 10 % free), and when this is over, to the address in `OPENHIS_ALERT_WEBHOOK` (Mattermost, Slack, Google Chat…). Without one, the audit log of the admin page has it

### Changed
- MySQL 8.4 instead of 8.0 for OpenMRS: no correction for 8.0 since April 2026. An existing database is converted at the first start, in a few seconds. **It cannot go back:** without the backup made before the upgrade, there is no way back to an older version of OpenHIS
- Each Monday, CI also looks for the images that get no correction any more, or will not in 90 days (`scripts/check_support.py`)

### Fixed
- DEF-128: a patient whose name has a letter that French does not have (`José Íñiguez`, `Nguyễn`, any name in Arabic), or a digit, never reached OpenELIS, and neither did the orders. The patients refused during the last week go by themselves after the upgrade; for the older ones, call `POST /integration-hub/api/atomfeed/trigger` once
- DEF-129: after the merge of two patients in OpenMRS, the patient portal only showed the laboratory results of the record that was kept, without saying so. The imaging exams done under a previous number of the patient were missing too, and the laboratory reports beyond the 200 newest. The hub now also finds the merges that no hospital number tells
- DEF-132: the dashboard only had four services, and said that all was well with OpenMRS, OpenELIS, Odoo or the imaging stopped. It has all of them, and checks them each minute
- DEF-133: when a database was stopped, `make backup` left it out and ended without an error. It now refuses, and `make restore` says what a backup does not have. **Look at the backups you keep:** `db/` must have a file in `openmrs`, `openelis`, `odoo` and `postgres`, according to your profiles
- DEF-134: when the database of OpenMRS was away just after the start of OpenMRS, nobody could sign in until somebody restarted it, and Docker said that it was healthy. It is now started again by itself
- When the software that receives the laboratory results is off, the HL7 gateway says so once an hour in its log, and no longer every 15 seconds

---

## [0.8.2-beta] — 2027-01-02

Two corrections, and services with fewer rights. **With the `imaging` profile and an AI image that is not one of the two
supplied ones, upgrade without waiting** (DEF-126). Follow the
[upgrade guide](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.8.2-beta/docs/upgrading-to-0.8.md#from-081-beta):
a few minutes, and no setting to change, unless a pipeline of yours calls another computer.

- **AI images.** They have no network any more. They could read the images and the laboratory results of every patient,
  and change them.
- **Two patients merged in OpenMRS.** The MPI proposes to merge them too, for the merges of the past as well. An
  administrator decides.
- **The services** run without the rights of root: a flaw in one of them gives less.

"Beta" and the known limits are those of 0.8.0-beta, below. Three more: the RIS, OpenELIS and Odoo keep both records after a
merge made in OpenMRS. An AI image still sees the files of the other analyses. The history of `master` was rewritten on
1 January 2027, with the same files: a copy of the repository that follows `master` needs `git fetch`, then
`git reset --hard origin/master`. The released versions did not change.

### Security
- T-24: the services run without the rights of root. The files of an existing site change owner at the first start, by themselves, and older versions can still read them. An AI pipeline of yours needs no change, whatever the account of its image; the two supplied ones have no right either
- DEF-126: an AI image no longer has a network. It was in the one of the services, and could read the images and the laboratory results of every patient, and change them. **Before the upgrade:** if a pipeline of yours calls another computer, read `POC_NETWORK` in `.env.example`

### Fixed
- DEF-127: two patients merged in OpenMRS stayed two patients in the MPI, and nobody knew. The pair now waits in the review queue of the MPI, where an administrator decides
- After a return to an older version, one waiting delivery that it does not know no longer stops all the others

---

## [0.8.1-beta] — 2027-01-01

Ten corrections, and nothing else. **Every site should upgrade without waiting:** a report, a result or a
correction could go to the record of another patient, and with the `imaging` profile, a flaw in one application gave the
whole server (DEF-125). Follow the
[upgrade guide](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.8.1-beta/docs/upgrading-to-0.8.md#from-080-beta):
a few minutes, and no setting to change.

- **The right patient.** An imaging report goes to the patient of its order, and an HL7 message to the patient of its
  hospital number, after a comparison of the name and the birth date. In the RIS, a report can no longer be signed on
  the exam of another patient. The upgrade does not move what is already in the wrong record: the guide says where to look.
- **Two records merged in OpenMRS.** The laboratory results and the imaging reports follow the patient, for the merges
  of the past too.
- **The server.** Only the AI controller can ask Docker for a container. Any program of the platform could, and so reach the
  whole disk.
- **Nothing left out without a word.** The recommendation of the radiologist is in OpenMRS. The answer to an HL7 result
  says what OpenMRS does not have. A result sent to another software has the number of its sample.

"Beta" and the known limits are those of 0.8.0-beta, below. One more: the MPI, the RIS, OpenELIS and Odoo keep both
records after a merge made in OpenMRS. The MPI and OpenELIS have a page to merge them.

### Security
- DEF-125: with the `imaging` profile, any program of the platform could ask Docker for a container that reads and writes the whole disk of the server: a flaw in one application, or an AI image, was enough to take the server. Only the AI controller can now

### Fixed
- DEF-116: an imaging report goes to the patient of its order. It went to the patient who had the hospital number that day, another one if the number had been corrected meanwhile
- DEF-117: an HL7 message goes to the patient whose number has the type `MR` in PID-3, else `PI`, else is alone there: the first one was used, even a visit number. It is refused when both the name and the birth date are those of somebody else. **Before the upgrade, check what the other software sends:** several numbers without one of these types are refused, and so is an update (A08) that changes both the name and the birth date
- DEF-118: in the RIS, a report can no longer be signed on the exam of another patient when the server is slow
- DEF-119: the answer to an HL7 result says what is not in OpenMRS: comments (`NTE`) and tests without a result
- DEF-120: the recommendation of the radiologist is in OpenMRS, and the findings when there is no impression
- DEF-121: a laboratory result, or its correction, follows a patient whose record was merged in OpenMRS
- DEF-122: in the MPI, the old number of a merged patient leads to the record that was kept
- DEF-123: the imaging reports follow a patient whose record was merged in OpenMRS, for the past merges too: OpenMRS left them in the record that is gone
- DEF-124: a laboratory result sent by HL7 to another software waits for the number of its sample, 10 minutes at most. On a slow server, it could leave without it

---

## [0.8.0-beta] — 2026-12-31

This version adds almost no function: it makes the platform **stable**, and closes two security holes.
**Every site with Odoo (`erp` profile) should upgrade without waiting:** its database and an account
with a public password were open to the whole network (DEF-103, DEF-104). Follow the
[upgrade guide](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.8.0-beta/docs/upgrading-to-0.8.md);
it also says what to do today if you cannot upgrade.

- **Power cuts.** Every service comes back by itself. The patients, orders, results and images that were
  accepted before the cut arrive everywhere, once.
- **Backups.** One backup is enough to have the whole site back on an empty machine, passwords and
  certificate included.
- **Months without a developer.** Logs, copies of images and memory have a limit, so that the disk and
  the memory of the server do not fill up.
- **Upgrades.** From 0.7, by the written guide: every table and file compared, nothing lost, and the way
  back tried too.
- **Up-to-date parts.** Keycloak 26 with its accounts in PostgreSQL, and Python libraries of fixed
  versions without known vulnerability on the day of the release.
- **The right patient everywhere.** OpenELIS exchanged the day and the month of birth dates, and could give a patient the
  name of the person to contact. A name corrected in OpenMRS stayed as it was in the other applications. After the
  upgrade, the hub compares every patient with OpenMRS and corrects the others: read "What changes for you" in the guide.
- **No result lost on the way.** A result validated while a part of OpenELIS was starting again never reached OpenMRS,
  without any message. It now waits its turn. The upgrade guide says how to send those of the past.
- **What the staff and the patients read.** An exam stopped in OpenMRS is no longer to be done in the RIS,
  and the RIS shows the hospital number. The patient portal shows the real appointments. **Patients may have asked
  for one in the old portal, where nobody saw it:** the upgrade guide says how to read these requests.
- **No open defect** in the [registry](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.8.0-beta/docs/task_planning/test-defect-report-2026-04-14.md).

"Beta": every point above was proven on trial installations, and no hospital has run it yet. Not certified
for clinical use: keep it inside a trusted network.

**Known limits**
- Each site must give LOINC codes to its laboratory tests and complete the OpenMRS dictionary. With
  the supplied one, haemoglobin is the only value that always reaches OpenMRS.
- OpenELIS takes no cancellation. When an order is stopped in OpenMRS after OpenELIS has read it, the audit log of
  the integration-hub says `order_not_stopped`: tell the laboratory.
- The pages of OpenMRS do not show the AI results yet (off by default).
- The products of Odoo's demonstration stay on the sites created before this version: archive them.

### Added
- T-12: CI refuses unused or unknown names, dates without a time zone and `except:` without a type (`ruff.toml`)
- T-20: `opm add-service` creates a service that checks the token and the roles, uses the shared SDK and refuses to start without its settings. It created one open to everybody
- T-21: `AUDIT_RETENTION_DAYS` limits the audit logs of the integration-hub, the MPI and the administration. The default, 0, keeps everything as before; see [data-retention.md](docs/explaining_the_project/data-retention.md)

### Changed
- ST-11: Keycloak 26.8.4 instead of 24, which gets no security fix any more. The first `make up` changes the accounts database in about a minute, and there is no way back: make a backup first
- ST-06: `libs/openhis_sdk/constraints.txt` has the exact version of every library, for the images, the tests and CI. Two builds of the same commit could get different code
- ST-04: the integration-hub tries again for a week what an application does not take, at least once an hour. It gave up after 8 minutes, until an administrator asked. In its audit log, `retry_continues` follows the first five failures
- ST-03: `make up` gives the PostgreSQL roles of the MPI and of Keycloak the passwords of `.env`: changing them there is enough, and a backup restored on a machine with other passwords starts
- ST-03: Keycloak keeps the accounts in the shared PostgreSQL (database `keycloak`), no longer in an embedded file (H2) that is not meant for production. An existing site is moved by the first `make up`, in about 25 s: same users, passwords, roles, settings and signing keys. The old file is kept in the volume `keycloak-data`, folder `h2-moved`. New setting `KEYCLOAK_DB_PASSWORD`; without it, `POSTGRES_PASSWORD`
- ST-02: Docker keeps at most 50 MB of log for each container. It kept every line for ever, until the disk was full
- `make` gives the active profiles to the containers when `.env` does not name them

### Fixed
- DEF-115: a patient or a result that OpenELIS saves while its FHIR store is starting again reaches OpenMRS later. It was lost, and nobody was told
- DEF-114: OpenELIS has the right birth dates. It exchanged the day and the month, up to the 12th, of the patients that it received. The hub corrects those already there
- DEF-113: in OpenELIS, filling in the person to contact no longer renames the patient, and a name corrected there is kept. OpenELIS stored each patient sent by the hub and the contact as one record
- DEF-111: a name, a birth date or a sex corrected in OpenMRS reaches the MPI, OpenELIS, Odoo and the RIS. It stayed as it was there. New event `patient.corrected`
- DEF-112: the integration-hub sends all the patients of an OpenMRS that was there before it, page by page. It only read the 100 changed last
- DEF-105: a long queue in the integration-hub no longer holds up the new patients, orders and results. After an outage, they waited until everything late had been tried
- DEF-106: the HL7 gateway shows a message as `sent` only when its receiver has it. Those that it only builds are `logged`. `ORM_MLLP_HOST` in `.env` gives the receiver of the orders: it had no effect
- DEF-107: an AI result that cannot be saved to the PACS no longer makes its analysis fail. The type `report` of a rule saves the DICOM report, and `all` every image: the first saved nothing, the second made every analysis fail
- DEF-108: an exam that a clinician stops or changes in OpenMRS is `CANCELLED` in the RIS. It was still to be done, or there twice. A laboratory order is taken back if OpenELIS has not read it yet; otherwise the audit log of the hub says `order_not_stopped`: tell the laboratory
- DEF-109: the RIS shows the hospital number, the birth date and the sex of the patient beside the name, on the printed report too. Every page shows the times in the time zone of the computer instead of UTC
- DEF-110: the patient portal shows the real appointments, from the appointment book of OpenMRS. The form to ask for one is gone: the patient read "we'll be in touch shortly", and nobody saw the request. **Read those already sent** ([upgrade guide](docs/upgrading-to-0.8.md)). The balance of $0.00 shown to everybody is gone too
- T-13: `make test-service SVC=mpi` finds the tests
- T-31: an audit row that the integration-hub cannot write is an error in its log. It was lost without a word
- DEF-102: a result that OpenMRS has filed, but whose answer was lost, is not sent a second time. After a power cut or a slow answer, a clinician could see the same laboratory result twice
- DEF-101: Keycloak, OpenMRS, OpenELIS and its FHIR store have a memory limit (`.env.example`, "Memory of the Java applications"). Together, they allowed themselves 145 % of the memory of the server. The memory estimates of `opm`, of the dashboard and of the guides are now measured: 6.6 GB for `emr,laboratory,analytics`, not 3.75
- DEF-099: the AI controller deletes its copies of the images when an analysis ends, and those of older versions at the first start. It kept them for ever: 2 GB after 110 analyses. Deleting a job deletes its files
- DEF-100: two AI analyses at the same time, the others wait (`POC_MAX_PARALLEL`). Up to 32 started at once, each with the right to 2 GB of memory
- DEF-098: `OPENHIS_PROFILES=`, what `opm init` writes for a site with `base` alone, starts no module. It started all of them
- DEF-097: a backup is enough to have the site back on an empty machine. It now has `.env` and the certificate, and `make restore` uses them; see [On a new machine](scripts/README.md#on-a-new-machine). A restore that fails says so, and does not start the applications: it said "Restore complete"
- DEF-096: the AI controller analyses a series of several images (CT, MR) when all of them are there. It started with the first one: a CT of 40 images was analysed on 11. The result of any analysis comes a minute later
- DEF-092: OpenELIS starts after a power cut, even before its database, and Docker restarts it when its application is dead. It redirected every request without end until someone restarted it
- DEF-093: the patients, orders and results of an outage of OpenMRS or OpenELIS longer than a few minutes reach them afterwards. Patients of the MPI were given up after 3 minutes, for ever
- DEF-094: an analysis that a restart of the AI controller interrupts runs again. It stayed "running" for ever, and its image could not be analysed again
- DEF-095: an image that arrives while the hub or the AI controller is down is announced when they are back
- DEF-091: `/admin/api/platform/profiles` and `/ram` know the active profiles
- T-19: `opm status` and `opm upgrade` do what they say. The first always got a 401 from the admin service. `opm upgrade` went on without a look at the health of each service, and started the old images of the services of this repository
- `opm` no longer waits without end for a Docker that does not answer

### Removed
- T-27: `docker-compose.yml` and `compose/docker-compose.yml`, no longer up to date: use `make up`
- T-28: `services/_legacy/` and the profile `legacy`, which started nothing. Remove `legacy` from `OPENHIS_PROFILES` if it is there. The tag `v0.7.0-alpha` has the code
- DEF-091: the page "Config" of the dashboard, `/admin/api/config` and `opm config`. No service ever read these eight settings: a changed `maintenance_mode` or `critical_alert_email` had no effect. The settings of a site are in `.env`
- DEF-091: `/admin/api/profiles/enable` and `/disable`, which answered "Enabled" and changed nothing: use `opm enable` and `opm disable`. `/admin/api/profiles/active` goes too: see `/admin/api/platform/profiles`

### Security
- DEF-103: **upgrade a site that has Odoo without waiting.** Any computer of the network could copy or delete the database of Odoo, without an account: its master password was the public default, whatever `.env` said. It now comes from `.env`, and nginx refuses these pages
- DEF-103: ports 8069 (Odoo) and 8082 (OpenELIS) answer to the server only. They served plain HTTP to the network, even behind a firewall. Use the address of the platform
- DEF-103: `opm nginx` applies the new configuration after a `git pull` or a `git checkout` on a running platform. It said "ok" and kept the old one
- DEF-104: Odoo no longer has the accounts of its demonstration, with public passwords, that read and changed the contacts of the patients and the stock. They are closed on existing sites, where the products of the demonstration stay: archive them in Odoo
- T-22: another site can no longer show a page of the platform inside its own (`X-Frame-Options`), and the address of a page is not sent outside (`Referrer-Policy`)
- DEF-097: a backup now contains the passwords of the site: keep the copies as safe as the server
- ST-06: a token without recipient (`aud`) or without end (`exp`) is refused. The library that read the tokens, `python-jose`, accepted them, and is no longer maintained: PyJWT replaces it
- ST-06: the Python libraries of every service are up to date: the old ones had 44 known vulnerabilities, today none. The workflow `Known vulnerabilities` checks them each Monday

---

## [0.7.0-alpha] — 2026-12-27

This version makes the clinical flows work from end to end, and closes several security holes:
**every site on 0.6.0-alpha should upgrade.** Follow the
[upgrade guide](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.7.0-alpha/docs/upgrading-to-0.7.md):
passwords and staff accounts need your attention.

- **Orders and results.** A laboratory or imaging order placed in OpenMRS reaches OpenELIS or the
  RIS. The results, their values and their corrections come back to the patient's record.
- **Identity.** Patients registered in OpenMRS reach the MPI, OpenELIS and Odoo. The MPI finds
  names without accents, in any order, and in Arabic script. A person confirms every merge.
- **HL7 v2.** Admissions and results received are filed in OpenMRS, and acknowledged for what
  really happened. Validated results can be sent to another software.
- **Sign-in.** One address over HTTPS, for every computer. The Keycloak roles give the rights in
  OpenMRS, OpenELIS and Odoo, and a deactivated user is out at once.
- **Security.** 0.6 ran with public default passwords whatever `.env` said, and a patient's
  account could open the laboratory, the HL7 messages and the settings of the platform.
- **No open defect** in the [registry](https://github.com/Reda-Abdellah/OpenHIS/blob/v0.7.0-alpha/docs/task_planning/test-defect-report-2026-04-14.md).
  The end-to-end suite passes on a new installation with every profile.

Still an alpha, not certified for clinical use: keep it inside a trusted network.

**Known limits**
- Each site must give LOINC codes to its laboratory tests and complete the OpenMRS dictionary. With
  the supplied one, haemoglobin is the only value that always reaches OpenMRS.
- The pages of OpenMRS do not show the AI results yet (off by default).
- `opm config` does not work: it does not sign in.
- Audit logs are never deleted.

**If you encrypted settings in OpenMRS:** it no longer uses the mounted
`openmrs-runtime.properties`. To keep reading these values, copy the old `encryption.key` and
`encryption.vector` into the file in the `openmrs-data` volume.
`KEYCLOAK_PUBLIC_URL` and `KEYCLOAK_HOSTNAME` are no longer read from `.env`: `OPENHIS_PUBLIC_URL`
replaces both.

### Added
- ai-controller: "To OpenMRS" switch in the Pipelines page (`to_openmrs` in `PATCH /api/pipelines/{id}`). The results of that imaging pipeline are filed in the record of the patient as preliminary observations, marked as not reviewed by a radiologist; the standard pages of the OpenMRS chart do not show them yet. Off by default, and refused for the demonstration pipelines (DEF-041)
- hl7: each laboratory result validated or corrected in OpenELIS can be sent to another software of the site as an HL7 ORU^R01. Off by default: set `ORU_MLLP_HOST` and `ORU_MLLP_PORT` in `.env`, and read the warning in `.env.example` first. Results wait for the receiver and are sent in order; a refused one can be sent again from the page of the HL7 gateway (DEF-059)
- integration-hub: subscribes to `identity.user-disabled`, which now carries the `username`, and ends the sessions of that user in OpenMRS and OpenELIS; new audit events `sessions_closed` and `sessions_not_closed` (DEF-075)
- opm: `opm init --public-url` and `opm set-address` choose the address users type in their browser, `https://<name or IPv4 address>` or `http://localhost`. It is kept in `OPENHIS_PUBLIC_URL`; nginx serves HTTPS itself, with a self-signed certificate if the site has none in `infra/ssl/` (DEF-047)
- RIS: `POST /api/reports/{id}/addendum` to correct or complete a final report; author, time and text are kept in `report_addenda` and the original text is never rewritten
- RIS: `GET /api/reports/{id}`; single reports are readable by the `internal-sync` machine role
- RIS: `/api/health` reports `hub_notifications_pending`
- hl7: event `observation.received`, published for each inbound ORU^R01 with every OBX grouped by order
- integration-hub: event `observation.synced`, published for each HL7 result filed in OpenMRS
- integration-hub: `GET /api/context/patients/{openmrs_id}/lab-reports` and `/imaging`, audited reads of one patient's record for the patient portal, with the new `patient-context` realm role (DEF-043)
- RIS: `GET /api/orders` takes an exact `mrn` filter; the `internal-sync` machine role can use the route with this filter only (DEF-043)
- integration-hub: `GET /api/context/counts` (new `platform-counts` role) — number of patients, active visits and lab tests, `null` for a source that could not be read
- RIS: `GET /api/orders/counts`, number of orders per status; ai-controller: `GET /api/jobs/stats`, number of jobs per status and average duration. Readable by the same roles as the lists and by the new `platform-counts` role

### Changed
- ai-controller: `REDIS_URL`, `KEYCLOAK_TOKEN_URL`, `KEYCLOAK_CLIENT_ID` and `KEYCLOAK_CLIENT_SECRET` are required at start-up, and `OPENELIS_URL` is no longer read: a `lab_result` pipeline gets the patient and the values from the integration-hub, in `payload.lab_result` instead of `payload.fhir_resource` (DEF-041)
- integration-hub: `lab_result.ready` has a third field, `version` (DEF-041)
- integration-hub: `lab_result.ready` is published as soon as the hub reads a validated result, no longer once OpenMRS accepted it; it is also published without the `emr` profile (DEF-059)
- integration-hub: `GET /api/context/lab-results/{report_id}` replaces `/api/context/diagnostic-report/{oe_id}`, which only the HL7 gateway used (DEF-059)
- integration-hub: new audit event `order_rejected`, once for each laboratory order that OpenELIS rejects, for example because no active test has its LOINC code (DEF-060)
- OpenELIS no longer requires a national number for a patient: OpenMRS gives none (`infra/openelis/SystemConfiguration.properties`, DEF-060)
- `compose/overrides/mllp-public.yml` is removed: `OPENHIS_MLLP_PORT` in `.env` opens the HL7 port to other computers (DEF-079)
- `compose/overrides/production.yml` is removed: Keycloak runs in production mode on every installation (DEF-078). Remove this file from your own commands; `make up` is enough
- Compose refuses to start without `KEYCLOAK_ADMIN_PASSWORD` in `.env`; `opm demo-render` generates one (DEF-076)
- opm: `opm render-infra` and `opm set-address` refuse an `.env` that still holds `CHANGE_ME_BEFORE_DEPLOY` (DEF-076)
- admin: `DELETE /api/identity/users/{id}` answers 404 for an unknown user (previously 503), and 503 when the user is disabled but the event bus does not answer (previously 200) (DEF-075)
- admin: `POST /api/identity/users` no longer answers `provisioned`; OpenMRS and OpenELIS create the account at the first sign-in (DEF-074)
- nginx: with an `https://` public address, requests for any other address are redirected to it, except `http://localhost` (DEF-047)
- analytics: metrics are `null` when their source could not be read. `active_encounters` is replaced by `active_visits` and `new_patients_today` by `patients_updated_today`; `ward_breakdown`, `lab_tat_hours` and `imaging_tat_hours`, never filled, are removed
- analytics: `OPENMRS_URL` and `OPENELIS_URL` are no longer read; new optional `INTEGRATION_HUB_URL` and `OPENHIS_PROFILES`
- integration-hub: event `imaging_order.routed`, published for each imaging order of OpenMRS and consumed by the RIS (DEF-051)
- RIS: imaging orders come from the event bus, no longer from OpenMRS. `REDIS_URL` is required at start-up and `OPENMRS_URL` is gone. Orders have two new fields, `exam` and `openmrs_order_id` (DEF-051)
- integration-hub: new audit event `order_not_routed`, once for each OpenMRS order that no department takes, or that has no LOINC code for the laboratory (DEF-052)
- patient-portal API: `/api/me/{appointments,diagnoses,allergies,results,imaging}` answer 503 when the source cannot be read (previously 200 with `[]`), and `/api/me/summary` returns `null` for a counter it could not read
- RIS: `PUT /api/reports/{id}` answers 409 once the report is FINAL or ADDENDUM, and the `ADDENDUM` status can no longer be set through `POST` or `PUT`
- RIS: `radiologist` in a request body is ignored; the author comes from the token
- integration-hub: the retry queue is kept in the hub's SQLite database and survives a restart; that file now holds FHIR payloads (PHI)
- integration-hub: webhook events are stored before they are acknowledged; `POST /api/atomfeed/trigger` also retries the items that had exhausted their retries
- integration-hub: `POST /api/events/report-final` accepts the `internal-sync` machine role and always reads the report from the RIS, ignoring any text in the event
- integration-hub: new audit event `poll_error` when a source system cannot be read, once per outage; the poll skips modules absent from `OPENHIS_PROFILES`
- hl7: inbound messages of an unsupported type (for example ADT^A11), without a PID-3 identifier, or holding several patients are now refused with `AR`; they used to be answered `AA` and ignored
- hl7: `POST /api/messages/inbound` answers after handling the message; `status` is `error` when handling failed
- hl7: an ADT^A03 for a patient without an open visit, and the registration of a patient without a first name, are refused with `AR`. An `AA` that leaves something out says so in MSA-3: ward of an A02, `""` or unknown code in an A08, visit already open for an A01, A40 that waits for a person
- MPI: confirming a duplicate (`POST /api/matching/candidates/{id}/resolve` with `confirmed_match`) now merges the two records. It requires `surviving_id` and the `admin` role; clinicians can still dismiss a pair (`confirmed_no_match`). `reviewed_by` and `performed_by` sent in a request body are ignored: the author is the authenticated caller (DEF-022)
- MPI: `GET /api/patients/lookup` by name matches whole names only, and `GET /fhir/Patient` matches `family` and `given` from their first letter (FHIR string search) instead of anywhere in the name; `name` is accepted with `birthdate` (DEF-023)
- patient-portal: `INTEGRATION_HUB_URL` replaces `RIS_URL` and `OPENELIS_URL` (DEF-043)
- integration-hub: a patient sent to OpenELIS carries its OpenMRS id as "ST Number", and one that is already there is no longer overwritten. A patient that OpenELIS refuses, for example for a name in Arabic script with its default settings, is audited as failed and retried; it used to be audited "ok" (DEF-043)
- ai-controller: results of the demonstration pipelines (`poc-*`) can no longer be saved to the PACS, and the page says that they are random (DEF-056)
- integration-hub: `/api/health` lists only the modules of `OPENHIS_PROFILES` (DEF-058)

### Fixed
- DEF-090: `make backup ARGS="--cold --keycloak-export"` exports the accounts of Keycloak; it used to leave them out
- DEF-089: `LOG_LEVEL`, `LOG_FORMAT`, `MLLP_MAX_MSG_BYTES`, `MPI_MATCH_THRESHOLD`, `MPI_FHIR_SYSTEM` and `ENV` in `.env` now reach the services; a value that a site had already written takes effect at the next `make up`. `ENV=production` stops the DICOM simulator. The security checklist asked for settings that do not exist, among them a certificate for the HL7 port, and for one that stops the platform ("Require SSL: all requests" in Keycloak): **read it again** if you followed it. Removed from `.env.example`, because nothing read them: `AUDIT_RETENTION_DAYS`, `PATIENT_DATA_RETENTION_YEARS`, `OPENELIS_FHIR_STORE_URL` and the twelve `*_KC_TOKEN_URL` and `*_KC_CLIENT_ID`
- DEF-088: a Keycloak account with the `patient` role, or without a role, could read the HL7 messages, the patients of the MPI and the audit logs, and change the configuration of the platform. These routes now ask for a staff role; those of the admin service ask for `admin`. **Existing sites:** a software that calls `/hl7/api`, `/mpi/fhir` or `/mpi/api/crossref` with its own Keycloak client needs the role `internal-sync`
- DEF-041: the hub is told of each completed AI job, and `ai.result.ready` is published. The rules of the AI controller on laboratory results now run, and run again when a result is corrected. **Existing sites** must add the Keycloak client `ai-controller-sa`: see DEF-041 in the defect registry. Without it the AI pages work as before, and the notices wait
- ai-controller: an image stored in Orthanc no longer starts the laboratory and clinical pipelines whose rule has no modality (DEF-041)
- DEF-085: the values of the laboratory results are in the results page of OpenMRS, and a result corrected in OpenELIS replaces the previous one. **Each site** must complete the dictionary of OpenMRS: a value needs a concept with the LOINC code of the test and its unit. Those refused are in the audit log (`value_route_failed`, `result_route_failed`) with the reason, and `POST /integration-hub/api/atomfeed/trigger` sends them again. **Existing sites:** the results of the last 7 days are sent
- DEF-086: the laboratory sees the hospital number (MRN) of a patient of OpenMRS or of the MPI, in the order entry form and the results page of OpenELIS ("Unique Health ID number"). A patient already in OpenELIS gets it with the next order
- DEF-087: when more than 50 laboratory results were validated within a minute, or while the integration-hub was stopped, the oldest never reached OpenMRS
- DEF-060: a laboratory order placed in OpenMRS becomes an incoming order of OpenELIS within about three minutes, with its patient, test, priority and prescriber. **Each site** must give LOINC codes to the tests of its catalogue: OpenELIS rejects the other orders. **Existing sites:** `make up` recreates OpenELIS; the orders sent before are not sent again
- DEF-083: the results of a patient went nowhere once the laboratory had saved an order for them: OpenELIS lost the link with OpenMRS
- DEF-084: OpenMRS refused every result validated in OpenELIS. **Existing sites:** `POST /integration-hub/api/atomfeed/trigger` sends them again
- DEF-082: a patient registered during `make backup` is no longer twice in OpenELIS, or missing in the MPI, after a restore
- **Security** — DEF-081: `make backup` closes the backups, which hold the patients, to the other accounts of the server. **Existing sites:** `chmod 700 backups` closes the older ones. If another account copies or restores the backups, use the account that makes them, or root, instead
- **Security** — DEF-080: `.env` and the files that `opm` renders with its passwords can no longer be read by the other accounts of the server. **Existing sites:** `chmod 600 .env && chmod 700 infra/keycloak infra/openmrs infra/openelis`
- DEF-079: `make up` and `opm up` no longer close the HL7 port of the site. **Existing sites** that opened it: write `OPENHIS_MLLP_PORT=2575` in `.env` before `make up`, or the analysers are cut off
- DEF-078: `make up` and `opm up` no longer put Keycloak back in development mode. **Existing sites:** `make up` recreates Keycloak: users and passwords are kept, everybody signs in again
- DEF-077: the production mode no longer stops Orthanc. `infra/orthanc/orthanc.production.json`, whose password no service could send, is removed
- **Security** — DEF-076: the Keycloak console no longer opens with `admin` / `admin` when `.env` sets no password. **Existing sites:** see DEF-076 in the defect registry
- DEF-075: disabling a user in the dashboard ends the sessions open in OpenMRS and OpenELIS at once; the user could go on working there. **Existing sites:** `make up` recreates both applications
- **Security** — DEF-074: any Keycloak account, even a `patient`, could sign in to OpenELIS and read every patient. OpenELIS now lets in `admin`, `lab-tech` and `clinician` only
- DEF-074: the Keycloak roles give the rights in OpenMRS and OpenELIS, at each sign-in: a new `clinician` or `lab-tech` can work at once. OpenMRS opens its current interface after the sign-in, no longer the old one. **Existing sites:** give the staff their Keycloak roles, then follow DEF-074 in the [defect registry](docs/task_planning/test-defect-report-2026-04-14.md); the rights given by hand in OpenMRS are replaced
- DEF-066: `admin` and `pharmacist` enter Odoo, as administrator and Inventory user; other roles are refused. Nobody can create an Odoo account without Keycloak any more, and deactivating a user in the dashboard closes the Odoo account. **Existing sites:** archive the portal users of Odoo that you do not know
- admin: users can be created in the dashboard again, with a temporary password to replace at the first sign-in; `POST /api/identity/users` answers 400 or 409 with the reason when Keycloak refuses a user (previously 503); deactivating a user ends the Keycloak sessions; the link to the Keycloak console works (DEF-073)
- DEF-071: Keycloak is reported healthy only when it answers and has its realm; `make health` always said that it was
- DEF-069: a patient whose sex is not known now reaches OpenELIS
- DEF-070: RIS, MPI and admin no longer sign the user out after 5 minutes, and a report being written in the RIS stays on screen when the session is over
- DEF-068: the DICOM viewer and Orthanc Explorer say why they cannot read the studies (session over, account not allowed, server stopped) instead of showing an empty list. The viewer and the HL7, analytics, AI controller and simulator pages now sign the user in and stay signed in while they are open, with or without the portal
- DEF-062: the DICOM viewer (OHIF) opens; it was a blank page
- DEF-063: a Keycloak sign-in to OpenELIS ends on its home page instead of `{"success":true}`
- DEF-064: OpenELIS is no longer reported healthy when it failed to start
- DEF-065: patients reach Odoo; every one of them was refused. **Existing sites:** `POST /integration-hub/api/atomfeed/trigger` sends those that were given up
- DEF-067: the set-up of Odoo no longer gives up when the machine is slow to create its database. **Existing sites:** if `odoo-init` ended in error, `make up` finishes it
- DEF-047: sign-in works from any computer, on the address chosen by the site, in all applications; it used to work only in a browser on the server itself
- DEF-061: users can sign in to OpenMRS right after an installation; it had to be restarted first. Its container is now healthy only once its sign-in page answers
- DEF-030: the root `.env` was never read by Compose, so stacks ran on the public default secrets and service-account logins failed after `opm init`; `compose/.env` now links to it, and `opm demo-render` refuses to contradict an existing `.env`
- DEF-031: the shared Postgres initialises with any `POSTGRES_USER` and uses `MPI_DB_PASS`
- DEF-032: nginx starts when a service is absent or still booting (502 on its routes only), follows recreated services, and is reloaded by `opm enable`/`disable`; image moved to nginx 1.28
- DEF-037: the `emr` profile starts with the current OpenMRS image; each site gets its own OpenMRS encryption key
- DEF-038: OpenELIS starts on a fresh install, including on hosts with a firewall
- DEF-039: services started before Redis receive events; analytics is connected to the bus; Redis no longer evicts the event stream when its memory is full
- OpenMRS no longer creates 50 fictitious patients on the first boot, and its health check allows 30 minutes
- Third-party images are pinned (OpenMRS, OpenELIS, Orthanc, OHIF, docker-socket-proxy): they no longer change without a commit
- CI: the smoke and e2e jobs install the platform like the quickstart and really run their tests; the smoke job runs on every pull request, both can be run on demand, and CI runs whatever the base branch of the pull request (DEF-072)
- DEF-048: OpenELIS takes `OPENELIS_PASSWORD` instead of keeping the public password of its image, and accepts the hub again
- DEF-035: users can be managed from the admin dashboard
- DEF-036: deactivating one user no longer archives every Odoo user
- CI: the unit job no longer fails on the MPI bus tests
- DEF-013: patient-portal sessions work when `KEYCLOAK_URL` is set — `/api/me` is protected by the portal session instead of the JWT middleware, which rejected every session token
- DEF-015: the patient portal no longer shows "No allergies recorded" (or an empty list of results, imaging, diagnoses or appointments) when the source system failed; the page says the section could not be loaded
- DEF-026: a report created directly as FINAL now gets `finalized_at`, completes its order and notifies the integration hub, like one finalised with `PUT`
- DEF-027: a final radiology report can no longer be silently rewritten or sent back to DRAFT
- DEF-028: a radiology report can no longer be signed with somebody else's name
- DEF-029: report notifications to the integration hub carry a service-account token, are stored with the report and retried until accepted (existing sites must give `service-account-ris-sa` the `internal-sync` realm role)
- DEF-016: patients, lab orders, results, imaging studies and AI results that could not be delivered are retried, then recorded as failed, instead of being lost or audited "ok"
- DEF-017: radiology reports reach OpenMRS with their text and under the right patient, once per report, addenda included; an unknown patient is a failure to retry
- DEF-018: hl7 stores every inbound message and acknowledges what really happened (`AA` handled, `AE` failed, `AR` refused); ORU^R01 observations are no longer dropped; a message sent again is handled once
- DEF-044: results received as HL7 ORU^R01 are filed in OpenMRS by the integration hub, one Observation per OBX. A result that OpenMRS cannot hold unchanged (unknown code, unit other than the one of its concept, qualitative or "<10" value for a numeric concept, withdrawn or pending status) is refused and shown as failed in the hub's audit log
- DEF-044: radiology reports carry a concept that OpenMRS knows, and an impression longer than 1024 characters stays readable in full as a linked Observation
- DEF-050: HL7 admissions reach OpenMRS: A01 and A04 register an unknown patient, A01 opens a visit, A03 closes it, A08 updates name, birth date and sex. **Existing sites:** restart OpenMRS once after `openmrs-init` has run, it keeps the old rights of the HL7 account in memory
- DEF-019: hl7 reads the character set given in MSH-18, falls back to UTF-8 then Windows-1252 without it, and no longer loses messages sent back to back without the optional CR
- DEF-021: an inbound ADT^A40 never merges patients. It puts the pair in the review queue of the MPI, with the application that asks and the record it wants to keep, and an administrator decides. It used to be answered `AA` while nothing happened. `patient.merged` is now published by the MPI, for every merge
- DEF-022: a duplicate confirmed in the MPI review queue stayed as two active records, and the audit trail recorded whatever reviewer name the caller typed. Pending pairs of a merged record now move to the surviving one
- DEF-023: MPI search ignores case, accents, spaces, hyphens and apostrophes, finds a full name typed in any order, and treats `%` and `_` as text
- DEF-024: names in Arabic and other non-Latin scripts are compared instead of being erased; Arabic spelling variants (hamza, alef maksura, ta marbuta, vowel marks, tatweel) count as the same letter. Letters such as ø, œ, ß and ł are transliterated
- DEF-025: a `patient.registered` event carrying the MRN of a merged record is applied to the surviving record instead of ending in the dead-letter queue
- DEF-040: an AI result that does not say whether it is normal is shown as "Undetermined" instead of "Normal"
- DEF-042: OpenMRS accepts the patient portal and the HL7 gateway, each with its own least-privilege account
- DEF-051: imaging orders placed in OpenMRS appear in the RIS worklist, with the name of the exam and the clinician's notes
- DEF-052: laboratory orders placed in OpenMRS are stored for OpenELIS, under the right patient. OpenELIS turns them into orders of its own since DEF-060
- DEF-054: a laboratory result is filed in OpenMRS under the patient it is about. When that patient is not certain, it is audited as failed and retried; it used to be filed under nobody and audited "ok"
- DEF-055: patients registered in OpenMRS reach the MPI, under the MRN of the hospital when they have one. **Existing sites** must delete the Redis keys `hub:dedup:patients` and `hub:dedup:patients-mpi` once to announce the patients already registered
- DEF-045: Keycloak keeps its users, passwords and settings when its container is recreated (new `keycloak-data` volume, included in `make backup`). **Existing sites** must export their realm first, see the defect report
- DEF-046: Keycloak starts in production mode
- DEF-043: the patient portal shows lab results and imaging reports, including corrected ones with their addenda. **Existing sites must add the `patient-context` realm role by hand** and give it to `service-account-patient-portal-sa`; see the defect report, also for the patients already registered
- DEF-049: the analytics dashboard shows "Unavailable" instead of 0 when a source cannot be read, reads its sources again, and opens for signed-in staff instead of answering 401, CSV downloads included. AI jobs store their duration (existing sites must create the realm role `platform-counts` and give it to `service-account-analytics-sa`)
- DEF-053: laboratory results read by the hub, the patient portal and the dashboard survive a restart; the OpenELIS FHIR store uses the shared Postgres instead of memory
- DEF-056: the AI and simulator pages work again for signed-in staff
- DEF-058: the hub no longer reports itself as degraded when OpenELIS works

### Removed
- RIS, MPI and admin: `GET /api/auth/config`, the variable `KEYCLOAK_SPA_CLIENT_ID` and the Keycloak client `openhis-admin-spa`; their pages sign in with `openhis-spa`, like the portal (DEF-070)

### Security
- DEF-033: the realm administrator password comes from `ADMIN_PASS` instead of being `admin` on every site, and a personal administrator account is removed. **Existing sites must change it by hand**: Keycloak imports the realm at first boot only
- DEF-034: the Keycloak client `openhis-admin-spa` redirected to any address, so a crafted link could steal a sign-in. New sites no longer have it. **Existing sites must delete it by hand**: see DEF-070 in the defect registry
- DEF-014: patient-portal sign-in is limited per MRN — 5 wrong answers block it for 15 minutes, doubling up to 24 hours, with 429 + `Retry-After`. An OpenMRS failure at sign-in is a 503, no longer "Invalid credentials"
- DEF-020: the hl7 HTTP API answered without a token because `KEYCLOAK_URL` was missing from its container; it is now set, and the service refuses to start without it
- DEF-057: the laboratory FHIR store no longer answers without a token to IPv6 clients of the server. **Existing sites** must run `opm nginx`, then `make restart SVC=nginx`

---

## [0.6.0-alpha] — 2026-07-10

First public alpha. The platform runs a full clinical stack (OpenMRS,
OpenELIS, Orthanc/OHIF, Odoo) behind one command, with a hardened
integration spine (FHIR R4 + Redis Streams), a measured MPI, a
deny-by-default auth harness, live-validated end-to-end scenarios and
**zero open defects** in the registry (DEF-001…DEF-012 all closed or
resolved). Not production-certified — deploy inside a trusted network
and read docs/explaining_the_project/security.md first.

### Added
- integration-hub context surface (`GET /api/context/diagnostic-report/{oe_id}`): hub-mediated, audit-logged OpenELIS read for native services, gated with the `internal-sync` machine role — used by the hl7 `lab_result.ready` consumer to build outbound ORU^R01 without direct OpenELIS access
- MPI FHIR R4 facade: PDQm-flavored `Patient` search plus IHE PIXm-style `$ihe-pix` cross-reference query (`services/mpi/routers/fhir.py`)
- CI-independent deny-by-default auth harness (`pytest tests/auth`): every native service booted with real RS256 JWT validation and asserted for the full 401/403/2xx triple
- Bus payload-contract tests pinning the exact field sets of `lab_order.routed` and `lab_result.ready`
- `openhis-opm` packaging: PyPI-ready distribution with a working `opm` console script and `opm --version`; French quickstart guide (`docs/quickstart.md`)
- `make backup` / `make restore`: profile-aware backup & restore tooling (`scripts/backup.sh`, `scripts/restore.sh`) with `--dry-run` plans, sha256 manifest, and a compose-driven completeness self-test
- MPI matching accuracy benchmark (`pytest tests/benchmarks`): precision/recall regression floors on a corpus of real-world name variants (diacritics, Arabic/French transliterations); methodology and figures in `docs/benchmarks/mpi-matching.md`
- `openhis_sdk.metrics`: Prometheus metrics for native services — `MetricsMiddleware` records `openhis_http_requests_total` and `openhis_http_request_duration_seconds` labeled by service/method/route-template/status; `metrics_router` exposes `GET /metrics` (JWT-exempt, in-network scrape only); pull-based `openhis_dlq_depth{stream}` gauge XLENs `openhis:events:dlq` at scrape time; `prometheus_client` backend with a zero-dependency text-exposition fallback; example alert rules in `infra/prometheus/alerts-example.yml`
- `integration-hub` service: bidirectional FHIR R4 sync between OpenMRS, OpenELIS, and Odoo
- Keycloak SSO with JWT middleware across all services
- `compose/profiles/` for selective stack deployment (emr, laboratory, imaging, erp, analytics)
- `services/_legacy/` folder to freeze `ehr`, `lis`, `pharmacy`, `fhir-bridge`

### Changed
- SDK bus consumers now ack only after successful handling — failed events stay pending, are retried via `XAUTOCLAIM`, and land on the bounded `openhis:events:dlq` dead-letter stream after `max_delivery` attempts (ADR 0005)
- Event-bus `MAXLEN` unified at 50 000 via `openhis_sdk.bus.MAXLEN`

- `services-legacy/` renamed to `services/_legacy/` to signal frozen status
- Documentation reorganized from flat `documentation/` into `docs/` with planning, adr, and reference sections
- Tests reorganized into `tests/unit/`, `tests/integration/`, and `tests/smoke/`

### Fixed
- DEF-004: MPI `matcher.find_candidates` no longer self-filters every candidate when neither the query nor the pool entries carry an id (guard is now `pid is not None and p.get("id") == pid`)
- DEF-001: integration-hub adapter health checks no longer require a Keycloak token — upstream liveness is probed unauthenticated, so "Keycloak down" is no longer misreported as "upstream down"
- DEF-007: analytics service no longer refuses every feature call with "KEYCLOAK_URL missing"
- DEF-008: outbound HL7 messages now persist `patient_id`/`patient_name` via the shared PID parser (ADT/ORU/ORM send routes and the bus-consumer outbound path)
- DEF-010: MPI now publishes `patient.synced` on the bus after REST patient create/update/merge and after cross-reference creation (new `services/mpi/bus.py`, fire-and-forget after the DB commit); the integration-hub's new `patient.synced` consumer (`app/bus_consumer.py`) resolves the master record + cross-references from the MPI (`internal-sync` machine read) and upserts the patient into OpenELIS — live confirmation blocked by DEF-012 (OpenELIS FHIR store)
- V-01 live validation fixes: `KEYCLOAK_AUDIENCE=openhis-platform` set for every `*-sa` service in compose (tokens carry the platform audience; the SDK otherwise expects `aud=<client_id>` and rejects every valid token); nginx `auth_request_set` renamed `$remote_user` → `$auth_user` (built-in variable collision crashed nginx at startup); `token.py` renamed `sa_token.py` in analytics/hl7/ris (stdlib `token` shadowing broke the analytics collector and hl7 imports — T-17); SDK redis pinned `<6` + consumer treats blocking-read timeouts as empty reads; analytics metrics API aligned with the V&V vocabulary (`patients`/`lab`/`imaging` aliases, default trend params, alias-aware export)
- New defects surfaced by V-01 and registered: DEF-011 (hub↔OpenMRS FHIR sync rejected under oauth2login SSO), DEF-012 (OpenELIS FHIR façade requires a backing FHIR store)
- DEF-012: new `oe-fhir-store` HAPI FHIR JPA server in the laboratory profile — OpenELIS's FHIR module is a façade that forwards every search/write to `org.openelisglobal.fhirstore.uri`; the store is addressed via the subnet-restricted `/oe-fhir-store/` nginx route (OE's JVM resolves only `localhost`). Closes DEF-010's live confirmation: e2e S1.6 (MPI patient → hub consumer → OpenELIS) now passes hard
- DEF-011: machine-token access to OpenMRS FHIR restored — the oauth2login module's `OAuth2ServiceAccountFilter` validates `Authorization: Bearer` JWTs (JWKS from `oauth2.properties` `keysUrl`) but requires a pre-existing OpenMRS user matching the token's `preferred_username`; a new `openmrs-init` one-shot container (emr profile) idempotently provisions `service-account-integration-hub-sa` (`infra/openmrs/init/10-service-accounts.sql`, password-less like the built-in `daemon` user). e2e S2.4/S2.6 now exercise the full report chain live (store → hub poll → OpenMRS push → audit)
- Lab-result reads target OpenELIS's backing FHIR store (`OPENELIS_FHIR_STORE_URL`, default `http://oe-fhir-store:8080/fhir`): OE's own FHIR servlet serves only Patient/Observation/Organization/Practitioner — DiagnosticReports surface exclusively on the store, where OE writes them
- OpenELIS adapter: `upsert_patient` no longer treats OE's empty-body 201 as a failure (the id rides in the Location header) — that bug made the bus consumer retry and create duplicate patients; the hub consumer additionally keeps a `master_id → oe_id` map in Redis because OE re-keys posted identifiers (`pat_guid`/`pat_uuid`) in its FHIR projection, so re-emitted events skip instead of duplicating
- `pytest tests/unit tests/integration` in a single invocation (= `make test`) no longer fails with `RuntimeError: There is no current event loop`

### Security
- T-02: ai-controller lockdown — pipeline/rules/jobs/saveback routes role-gated; pipeline containers restricted to the `POC_ALLOWED_IMAGES` allowlist and run with memory/CPU/pids caps plus `no-new-privileges`
- T-03: every admin router mutation now requires auth + roles and writes an audit row (closes DEF-002)
- T-05: RIS and MPI routes now enforce role checks (`require_roles`) on reads and writes
- T-06: integration-hub event-ingest endpoints gated with the `internal-sync`/`admin` machine roles; DICOM simulator locked to dev mode + auth
- MPI matcher (T-16): duplicate threshold 0.70 → 0.75 (env-overridable via `MPI_MATCH_THRESHOLD`), diacritics transliterated instead of dropped, Metaphone phonetic floor for spelling variants (ADR 0006)
- Infra hardening pass: all hardcoded compose credentials externalized to env vars with dev-safe defaults (`${VAR:-dev_value}` — OpenMRS, OpenELIS, Odoo); Redis AUTH support via `REDIS_PASSWORD` (empty = dev unchanged); Keycloak realm and OpenELIS `extra.properties` now rendered from `.j2` templates by `opm init` (rendered files gitignored — no client secrets in git); Orthanc production config with `AuthenticationEnabled` + plugin Keycloak client-credentials auth (`orthanc-sa` service account); ai-controller reaches Docker through a least-privilege `docker-socket-proxy` instead of mounting `/var/run/docker.sock`; self-signed dev TLS cert generator (`scripts/gen_dev_certs.sh`)
- nginx njs guard now verifies RS256 JWT signatures against the Keycloak JWKS (was structure/expiry only) and is wired via `auth_request`; machine-to-machine FHIR routes restricted to the pinned `openhis-net` subnet (172.28.0.0/16)
- HL7 MLLP port 2575 no longer host-published — internal-only by default, deliberate re-exposure via `compose/overrides/mllp-public.yml` (T-08)
- `make up` now refuses to start when the rendered Keycloak realm is missing, pointing at `opm init` (prevents silent every-login-fails deployments)
- `DEV_MODE=true` (JWT bypass) now refuses to boot unless `ENV=development` — the bypass is structurally unreachable in staging/production

### Removed
- Standalone `ehr`, `lis`, `pharmacy` services as primary deployments (replaced by OpenMRS / OpenELIS / Odoo)

---

## [0.5.0] — 2025-01-01

### Added
- OpenMRS 3 + OpenELIS + Odoo 17 as primary clinical applications
- NGINX JWT authentication and role-based access control
- AI controller with CT/X-ray pipeline workers

---

_Full release history available in the [git log](https://github.com/your-org/openhis/commits/main)._
