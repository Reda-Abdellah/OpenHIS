# Upgrading an existing site to 0.8

For the person who runs the server. A new site follows the [quickstart](quickstart.md) instead. This page is
for 0.7. From a version 0.8, go to [From 0.8.2-beta](#from-082-beta), [From 0.8.1-beta](#from-081-beta) or
[From 0.8.0-beta](#from-080-beta), at the end. From 0.6, do the [upgrade to 0.7](upgrading-to-0.7.md) first.

**Never run `opm init` on an existing site:** it replaces every password, and the databases keep
the old ones.

Tried twice with the five modules, with patients, orders, results, images, stock and staff accounts:
every table and file was compared before and after, and nothing was lost. The way back to 0.7 was tried
too. The site was small and the platform was stopped for about two minutes; with more data, count the
time of the backup.

**With Odoo (`erp` profile), upgrade without waiting.** In 0.7 and before, any computer of the network could
copy or delete the database of Odoo without an account, and the public account `demo` could read and write the
contacts of the patients (DEF-103, DEF-104). If you cannot upgrade today: write a strong value after
`admin_passwd =` in `infra/odoo/odoo.conf`, run `make restart SVC=odoo`, then archive the users `demo` and
`portal` in Odoo (*Settings → Users*).

Before you start, look for copies made by others, because the upgrade erases this log:
`make logs-service SVC=odoo` has a line for each request to `/web/database/`.

## The upgrade

Run every command in the folder of the platform, with its Python environment active
(`source venv_openhis/bin/activate`).

1. Make a full backup. It stops the platform, which stays stopped until step 4:

   ```bash
   make backup ARGS="--cold"
   cp -a .env infra/ssl "$(ls -dt backups/*/ | head -1)"
   ```

   The second line matters: the backups of 0.7 do not have the passwords. **Do not go on without this
   backup.** It is the only way back.

2. Get the new version. The first line drops a file that `opm` generated, and that blocks the second:

   ```bash
   git checkout -- infra/nginx/nginx.conf
   git fetch --tags && git checkout v0.8.3-beta
   pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
   ```

3. If `OPENHIS_PROFILES` names `legacy` in `.env`, remove it from the list. Nothing else is required
   there. Then write the configuration files again:

   ```bash
   opm render-infra
   opm nginx --no-reload
   ```

4. Build and start. `make up` alone would keep the old images:

   ```bash
   make up-build
   make health
   ```

   Keycloak moves the accounts to PostgreSQL before it answers: same users, same passwords.

5. Check the site: sign in, open a patient, and look at the services in the dashboard. Then give back
   the disk space of the old images with `docker image prune`.

## What changes for you

Read also what changes [since 0.8.0](#what-changes-since-080), [since 0.8.1](#what-changes-since-081) and
[since 0.8.2](#what-changes-since-082).

- **Appointment requests of the patient portal** (`analytics` profile). Until 0.7, patients could send one, and no
  page showed it to the staff (DEF-110). The form is gone. **Read those already sent, and call these patients:**

  ```bash
  docker compose -f compose/base.yml -f compose/profiles/analytics.yml exec patient-portal \
    python -c "import sqlite3; [print(*r, sep=' | ') for r in sqlite3.connect('/data/portal.db').execute('SELECT created_at, patient_mrn, department, preferred_date, reason FROM appointment_requests')]"
  ```

- **Names, birth dates and sex.** Until 0.7, many birth dates are wrong in OpenELIS: the day and the month are exchanged
  (2 January became 1 February). A patient could also take the name of the person to contact, and a correction made in
  OpenMRS stayed there (DEF-111 to DEF-114). After the upgrade, the hub compares every patient, and gives OpenELIS, the
  MPI, the RIS and Odoo what OpenMRS has. Count about one second for each patient. Its audit log has a row
  `patient_corrected` for each patient changed in OpenELIS or in Odoo.
  - **If your staff corrected a patient in one of these applications only, do it in OpenMRS too**, before the upgrade.
    For a patient who is not in OpenMRS, do it in the MPI.
  - The hub does not know the patients that the laboratory registered itself. Check the birth dates of those born from
    the 1st to the 12th of a month: each change of the record exchanged the day and the month.
  - A patient who had taken the name of the person to contact also has the telephone number and the e-mail of this
    person: type them again in OpenELIS.
  - The RIS and Odoo know a patient by the hospital number only. If a number went from one patient to another, the
    audit log has `patient_number_reused`: look at the exams of both in the RIS, and give the second one another number.
  - Results already printed may have the wrong birth date.
- **Laboratory results that never reached OpenMRS** (DEF-115). Until 0.7, a result validated while a part of OpenELIS
  was starting again stayed in OpenELIS, without any message. To send those of the past, sign in to OpenELIS as an
  administrator, then open this address once in the same browser: `<address of the site>/OpenELIS-Global/OEToFhir?checkAll=true`.
  The answer has `"batchFailure":0`. OpenMRS and the other software of the site get only the missing results. With years
  of results, do it outside the busy hours.
- **Exams stopped in OpenMRS before the upgrade** are still in the worklist of the RIS (DEF-108): cancel them there.
- **Odoo.** The products, contacts and transfers of Odoo's demonstration stay on your site: archive them
  (*Inventory → Products*).
- **Ports 8069 (Odoo) and 8082 (OpenELIS)** answer to the server only. A program on another computer that uses
  one of them must use the address of the platform.
- **Memory.** Each Java application now has a limit, made for a server of 8 GB. With more memory and
  many users, raise that of OpenMRS first: see "Memory of the Java applications" in `.env.example`.
- **Audit logs** can have a limit of age (`AUDIT_RETENTION_DAYS`). By default, everything is kept.
- **Backups** now contain the passwords and the certificate of the site: keep them as safe as the
  server. `make restore` alone brings the site back on an empty machine, see
  [On a new machine](../scripts/README.md#on-a-new-machine).
- **Results and orders that 0.7 had given up** are not sent again by themselves:
  `POST /integration-hub/api/atomfeed/trigger`, with the token of an administrator.
- **CT and MR series analysed by an AI pipeline of yours** before this version were probably analysed
  in part (DEF-096). Run them again if the result matters.
- **Other software** with its own Keycloak client: its token must name `openhis-platform` as audience and
  have an end. A token without them is now refused.
- `opm config` and the page "Config" of the dashboard are gone: no service read these settings.

## Going back to 0.7

What was entered since the upgrade is lost. With Odoo, the two security holes of 0.7 are open again: do what
the top of this page says for a site that cannot be upgraded. With the backup of step 1:

```bash
make down
git checkout -- infra/nginx/nginx.conf
git checkout v0.7.0-alpha
pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
cp -a backups/<date>/.env .env
opm render-infra
opm nginx --no-reload
make build
make restore BACKUP=backups/<date>
```

## From 0.8.2-beta

Look at your version of Docker first (`docker --version`). With a version older than 26, everything works as before, but an
AI image can still read the files of the other analyses (DEF-130).

Every service must run (`make health`). The backup of the first line is still made by version 0.8.2, which leaves out a
database that is stopped, and ends without an error (DEF-133): if one of its messages says `is not running`, start the stack
and make the backup again before you go on.

In the folder of the platform, with its Python environment active:

```bash
make backup
git checkout -- infra/nginx/nginx.conf
git fetch --tags && git checkout v0.8.3-beta
pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
opm render-infra
opm nginx --no-reload
make up-build
make health
```

With the `emr` profile, the database of OpenMRS is converted to MySQL 8.4 at the first start, in a few seconds. An older
version cannot read it any more: **without the backup of the first line, there is no way back.** What was entered since
the upgrade is then lost:

```bash
make down
git checkout -- infra/nginx/nginx.conf
git checkout v0.8.2-beta
pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
opm render-infra
opm nginx --no-reload
make build
make restore BACKUP=backups/<date>
```

### What changes since 0.8.2

- **Patients that the laboratory never received.** OpenELIS refused a name with a letter that French does not have, or a
  digit, and the orders of this patient with it (DEF-128). Those of the last week go by themselves after the upgrade. For the
  older ones, call `POST /integration-hub/api/atomfeed/trigger` once, with the token of an administrator.
- **The dashboard has every application**, and can tell you when one is down, or the disk almost full: see
  `OPENHIS_ALERT_WEBHOOK` in `.env.example`.
- **`make backup` refuses to leave out a database**, and `make restore` says what an older backup does not have.
- **A log of the sign-ins**, that you turn on once: see [below](#the-log-of-the-sign-ins).
- **The logs no longer name the patients.** Those you copied before the upgrade do: keep them as safe as the backups.

## From 0.8.1-beta

With the `imaging` profile and an AI image of your own, or of somebody else, upgrade without waiting: this image could read
the images and the laboratory results of every patient, and change them (DEF-126). If you cannot upgrade today, keep only
the images that you trust in `POC_ALLOWED_IMAGES`. The two supplied ones call nobody.

Before you start, if one of your pipelines calls another computer, read `POC_NETWORK` in `.env.example` of the new version:
by default, an AI image has no network any more.

Then do what [From 0.8.2-beta](#from-082-beta) says. To go back, its commands are the same, with `v0.8.1-beta`. Read also
[what changes since 0.8.2](#what-changes-since-082).

### What changes since 0.8.1

- **Two patients merged in OpenMRS.** The pair is in the review queue of the MPI (*Match Review*), the past merges too, in the
  minutes after the upgrade. Nothing is merged there before an administrator confirms.
- **The services run without the rights of root.** Their files change owner at the first start, by themselves. If a program
  of yours reads the volumes of Docker, it must run as root, or as the account 10001.

## From 0.8.0-beta

Upgrade without waiting: in 0.8.0 and before, a report, a result or a correction could go to the record of another
patient (DEF-116 to DEF-118). With the `imaging` profile, a flaw in one application, or an AI image, was enough to
take the whole server (DEF-125). If you cannot upgrade today, run `docker stop openhis-docker-socket-proxy-1`: the AI
analyses then fail, and the rest works.

Before you start, ask for two or three messages of each software that sends HL7 to the platform, and look at `PID-3`.
Several numbers there need a type (fifth component): `MR` for the hospital number, else `PI`. Without it, the new version
refuses the message, because it cannot know which number is the patient's. A number that is alone needs nothing.

Then do what [From 0.8.2-beta](#from-082-beta) says. To go back, its commands are the same, with `v0.8.0-beta`. Read also
[what changes since 0.8.1](#what-changes-since-081) and [since 0.8.2](#what-changes-since-082).

### What changes since 0.8.0

- **Two records merged in OpenMRS.** In the minutes after the upgrade, the hub files the imaging reports of the past merges
  in the record that was kept. Its audit log has a row `patient_merged` for each one.
- **An update (A08) that changes both the name and the birth date** of a patient is refused, unless the patient is
  registered as `UNKNOWN` or `INCONNU`: correct the patient in OpenMRS.
- **Comments and tests without a result** in an HL7 result: the answer to the sender says that OpenMRS does not have them.
- **The results sent by HL7 to another software** may leave later, 10 minutes at most: they wait for the number of their
  sample.

### Documents already in the wrong record

The upgrade does not move them. Two searches say which records to look at, in OpenMRS.

**HL7 messages.** This command lists those filed with another number than the patient's:

```bash
docker compose -f compose/base.yml exec -T hl7 python <<'END'
from database import get_db
from parser import parse
with get_db() as db:
    for m in db.execute("SELECT * FROM messages WHERE direction='inbound' AND status='processed'"):
        number = parse(m["raw"])["mrn"]
        if number != m["patient_id"]:
            print(m["created_at"], m["msg_type"], "- message", m["id"], "- filed for", m["patient_id"],
                  "- should be", number or "one of several numbers: see PID-3")
END
```

**Imaging reports.** One can be wrong when the hospital number of a patient was corrected, then given to somebody else. This
command lists the patients whose number changed, or had belonged to another patient:

```bash
docker compose -f compose/base.yml exec -T integration-hub python <<'END'
import sqlite3
for line in sqlite3.connect("/data/hub-audit.db").execute(
        "SELECT ts, event_type, resource_id FROM audit_events "
        "WHERE event_type IN ('patient_number_changed', 'patient_number_reused') ORDER BY id"):
    print(*line)
END
```

The last column opens the patient: `<address of the site>/openmrs/spa/patient/<last column>/chart`. Compare the reports there
with the exams of the patient in the RIS.

## The log of the sign-ins

Since version 0.8.3, a new site keeps a log of the sign-ins, the refused ones too, and of the changes to the accounts
(*Events* in the Keycloak console). An existing site has the settings of its first day. To turn it on there, once, with the
password of the Keycloak console (`KEYCLOAK_ADMIN_PASSWORD` in `.env`):

```bash
KC="docker compose -f compose/base.yml exec keycloak /opt/keycloak/bin/kcadm.sh"
$KC config credentials --server http://localhost:8080/keycloak --realm master --user admin
$KC update events/config -r openhis -s eventsEnabled=true -s adminEventsEnabled=true -s 'enabledEventTypes=["LOGIN","LOGIN_ERROR","LOGOUT","UPDATE_CREDENTIAL","UPDATE_CREDENTIAL_ERROR","REMOVE_CREDENTIAL","UPDATE_EMAIL","IMPERSONATE","USER_DISABLED_BY_TEMPORARY_LOCKOUT","USER_DISABLED_BY_PERMANENT_LOCKOUT"]'
```
