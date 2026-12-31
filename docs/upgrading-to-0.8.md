# Upgrading an existing site from 0.7 to 0.8

For the person who runs the server. A new site follows the [quickstart](quickstart.md) instead. From
0.6, do the [upgrade to 0.7](upgrading-to-0.7.md) first.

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
   git fetch --tags && git checkout v0.8.0-beta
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
