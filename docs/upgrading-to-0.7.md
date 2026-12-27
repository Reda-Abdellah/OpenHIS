# Upgrading an existing site to 0.7

For the person who runs the server. A new site follows the [quickstart](quickstart.md) instead.

**Never run `opm init` on an existing site:** it replaces every password, and the databases keep
the old ones.

## From v0.6.0-alpha

Tried on a real 0.6 installation of the `base` profile: the patients of the MPI and the data of
the dashboard are kept. **Not tried with OpenMRS, OpenELIS, Odoo or Orthanc data:** restore your
backup on another machine and practise there first.

Two things change more than the rest:

- **0.6 ignored `.env`** and ran with public default passwords. 0.7 reads it, so the databases must
  get the passwords written there.
- **0.6 did not keep the accounts of Keycloak** in a volume. 0.7 starts with a new Keycloak: the
  staff accounts must be created again. The administrator signs in with `ADMIN_USER` and `ADMIN_PASS`.

1. With Odoo: sign in as its `admin` and change the password to the value of `ODOO_ADMIN_PASS` in
   `.env`. Its set-up fails otherwise.

2. Save the list of accounts, then make a full backup. The second command stops the platform:

   ```bash
   make backup ARGS="--keycloak-export"
   make backup ARGS="--cold"
   ```

   The accounts and their roles are in `backups/<date>/keycloak/openhis-users-0.json`. Two of them
   came with 0.6: `admin`, and an administrator account that is not yours. Do not create the second
   one again (DEF-033).

3. Get the new version. The first line drops a file that 0.6 generated, and that blocks the second:

   ```bash
   git checkout -- infra/nginx/nginx.conf
   git fetch --tags && git checkout v0.7.0-alpha
   ```

4. Complete `.env`. 0.6 created the database user `orthanc`, whatever `.env` said:

   ```bash
   sed -i 's/^POSTGRES_USER=.*/POSTGRES_USER=orthanc/' .env
   echo "AI_CONTROLLER_KC_CLIENT_SECRET=$(openssl rand -hex 32)" >> .env
   ```

   If you had created a `compose/.env` yourself, 0.6 did read your passwords. Move that file away
   before step 3, and leave `POSTGRES_USER` as it was.

5. Choose the address that the staff types in the browser. This also writes the configuration files:

   ```bash
   opm set-address https://his.example.org      # or http://localhost, for this computer only
   ```

6. Give the databases the passwords of `.env`:

   ```bash
   docker compose -f compose/base.yml up -d --wait postgres
   docker compose -f compose/base.yml exec -T postgres bash <<'END'
   psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
     -c "ALTER ROLE \"$POSTGRES_USER\" PASSWORD '$POSTGRES_PASSWORD'" \
     -c "ALTER ROLE mpi PASSWORD '$MPI_DB_PASS'"
   END
   ```

7. Build and start. `make up` alone would keep the old images:

   ```bash
   make up-build
   make health
   ```

8. Create the staff accounts in the dashboard, with their roles. The roles now give the rights in
   OpenMRS, OpenELIS and Odoo.

9. With OpenMRS: change the password of its own `admin` user, which 0.6 left at the public
   `Admin123`. If you had encrypted settings, see `encryption.key` in the
   [changelog](../CHANGELOG.md).

10. With the HL7 port open to analysers: write `OPENHIS_MLLP_PORT=2575` in `.env`, then `make up`.
    The file `compose/overrides/mllp-public.yml` is gone.

11. Close the older backups to the other accounts of the server: `chmod 700 backups`.

## From a copy of `master` taken after 0.6

Keycloak has kept its accounts since the end of December 2026, so it does not receive the new
roles and clients by itself. Each of these entries of the
[defect registry](task_planning/test-defect-report-2026-04-14.md) has the commands. Do those that
came after your copy:

| Entry | What to do in Keycloak |
|---|---|
| DEF-076 | Change the password of the console, which may still be `admin` |
| DEF-033 | Change the password of `admin`; delete the extra administrator account |
| DEF-070 | Delete the client `openhis-admin-spa` |
| DEF-047 | Let four clients use the address of the site |
| DEF-035 | Give three roles to the service account of `openhis-platform` |
| DEF-029, DEF-043, DEF-049 | Give their role to the RIS, the patient portal and the analytics |
| DEF-041 | Add the client `ai-controller-sa` |

Then `opm render-infra`, `opm nginx` and `make up-build`. For DEF-057 and DEF-074, also restart
nginx, OpenMRS and OpenELIS: `make restart SVC="nginx openmrs openelis"`.

## After the upgrade, on every site

- **Laboratory.** Give LOINC codes to the tests of the OpenELIS catalogue, and complete the
  dictionary of OpenMRS: see section 7 of the [quickstart](quickstart.md). Without them, orders and
  values are refused, and the audit log of the integration-hub says which ones.
- **Send again what older versions could not deliver:** `POST /integration-hub/api/atomfeed/trigger`,
  with the token of an administrator.
- **Other software** that calls the HL7 gateway or the MPI with its own Keycloak client needs the
  role `internal-sync` (DEF-088).
- **Read the [security checklist](explaining_the_project/security.md) again.** Some of its older
  advice did nothing, and one setting stopped the platform (DEF-089).
