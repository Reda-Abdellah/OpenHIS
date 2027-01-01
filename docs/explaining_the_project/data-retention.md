# Data Retention Policy

How long OpenHIS keeps data, and what each site has to do itself.

**OpenHIS deletes no patient data, and no audit log unless you ask for it.** Follow the size of
the volumes, and apply the rules of your country with the tools of each application.

## Audit logs

By default the three audit logs of the table below are kept for ever. To limit them, write the
number of days in `.env`, then run `make up`:

```
AUDIT_RETENTION_DAYS=2190     # 6 years
```

- The integration-hub, the MPI and the administration delete the older rows at their start, then
  once a day. Each deletion leaves a row in the log, with the number of rows and the date.
- **It is final.** Make a backup before you set or lower the value. The backups keep the old rows.
- The files do not get smaller: the free space is used again.
- A value that is not a number of days stops these three services, and their log says why.

## Minimum retention

| Jurisdiction | Regulation | Minimum retention |
|---|---|---|
| USA | HIPAA | 6 years from creation or last effective date |
| EU | GDPR + national law | Varies; typically 5–10 years for medical records |
| France | Code de la Santé Publique | 20 years for adult records |

## What is kept, and where

| Data | Where | How long |
|---|---|---|
| Medical records, laboratory, stock, images | OpenMRS, OpenELIS, Odoo, Orthanc | until someone deletes them there |
| Patients of the MPI | PostgreSQL (`pg-data`) | no limit |
| Audit log of the MPI | PostgreSQL (`pg-data`) | `AUDIT_RETENTION_DAYS`, no limit by default |
| Audit log of the exchanges between systems | SQLite (`hub-audit`) | `AUDIT_RETENTION_DAYS`, no limit by default |
| Audit log of the administration | SQLite (`admin-data`) | `AUDIT_RETENTION_DAYS`, no limit by default |
| Sign-ins and changes to the accounts, with the address of the computer | PostgreSQL (`pg-data`) | no limit by default; *Realm settings → Events* in the Keycloak console sets one |
| HL7 messages, with their content | SQLite (`hl7-data`) | no limit |
| Imaging orders and reports | SQLite (`ris-data`) | no limit |
| AI jobs and the files of their results | `ai-controller-db`, `ai-jobs` | no limit; deleting a job deletes its files. The images of an analysis are deleted when it ends |
| Appointment requests left in the patient portal before 0.8 (DEF-110) | SQLite (`portal-sessions`) | no limit |
| Dashboard figures, without patient data | SQLite (`analytics-data`) | 90 days |
| Events of the bus | Redis (`redis-data`) | the last 50,000, and the last 10,000 that could not be handled |

`make backup` copies those of the active profiles.

## Right to Erasure (GDPR Article 17)

OpenHIS does not implement automated right-to-erasure workflows.
Operators requiring GDPR compliance must:

1. Identify all data stores containing the patient's identifiers: the table above, and the backups
2. Delete or anonymise records in: MPI, OpenMRS, OpenELIS, Odoo, Orthanc
3. Remove the patient's cross-reference entries from the MPI
4. Document the erasure action

A future `opm gdpr-erase --patient-id <uuid>` command is planned.
