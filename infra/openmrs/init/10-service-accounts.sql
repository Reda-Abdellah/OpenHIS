-- Machine service-account users (D-01 / DEF-011).
--
-- The oauth2login module's OAuth2ServiceAccountFilter authenticates
-- Authorization: Bearer <JWT> requests (signature verified against
-- oauth2.properties keysUrl) but REQUIRES a pre-existing OpenMRS user
-- whose username matches the token's preferred_username claim — for a
-- Keycloak client-credentials token that is "service-account-<client>".
-- No password: like the built-in `daemon` user, these accounts can only
-- authenticate via a verified JWT.
--
-- Idempotent: applied by the openmrs-init one-shot container on every
-- `up`; re-running is a no-op.

-- integration-hub-sa — the FHIR sync worker + event push adapters
INSERT INTO person (gender, creator, date_created, uuid)
SELECT '', 1, NOW(), 'c3d4e5f6-0000-4000-8000-000000000101'
WHERE NOT EXISTS (
  SELECT 1 FROM person WHERE uuid = 'c3d4e5f6-0000-4000-8000-000000000101');

SET @pid := (SELECT person_id FROM person
             WHERE uuid = 'c3d4e5f6-0000-4000-8000-000000000101');

INSERT INTO person_name (preferred, person_id, given_name, family_name,
                         creator, date_created, uuid)
SELECT 1, @pid, 'Integration', 'Hub', 1, NOW(),
       'c3d4e5f6-0000-4000-8000-000000000102'
WHERE NOT EXISTS (
  SELECT 1 FROM person_name
  WHERE uuid = 'c3d4e5f6-0000-4000-8000-000000000102');

INSERT INTO users (system_id, username, password, salt, creator,
                   date_created, person_id, retired, uuid)
SELECT 'integration-hub-sa', 'service-account-integration-hub-sa',
       NULL, NULL, 1, NOW(), @pid, 0,
       'c3d4e5f6-0000-4000-8000-000000000103'
WHERE NOT EXISTS (
  SELECT 1 FROM users WHERE username = 'service-account-integration-hub-sa');

SET @uid := (SELECT user_id FROM users
             WHERE username = 'service-account-integration-hub-sa');

-- Full API privileges: the account is machine-only, bearer-only, and the
-- FHIR routes it uses are subnet-restricted at nginx.
INSERT INTO user_role (user_id, role)
SELECT @uid, 'System Developer'
WHERE NOT EXISTS (
  SELECT 1 FROM user_role WHERE user_id = @uid AND role = 'System Developer');

-- patient-portal-sa, hl7-sa and ris-sa — least privilege: only the FHIR calls
-- each service makes. Without these users OpenMRS refuses their tokens.
INSERT INTO role (role, description, uuid)
SELECT * FROM (
  SELECT 'OpenHIS: Patient Portal' AS role,
         'Reads the record of the patient who signed in to the portal' AS description,
         'c3d4e5f6-0000-4000-8000-000000000201' AS uuid
  UNION ALL
  SELECT 'OpenHIS: HL7 Gateway',
         'Registers patients and encounters received as HL7 ADT messages',
         'c3d4e5f6-0000-4000-8000-000000000202'
  UNION ALL
  SELECT 'OpenHIS: RIS',
         'Reads imaging orders and the patients they are for',
         'c3d4e5f6-0000-4000-8000-000000000203'
) AS wanted
WHERE NOT EXISTS (SELECT 1 FROM role r WHERE r.role = wanted.role);

INSERT IGNORE INTO role_privilege (role, privilege)
SELECT 'OpenHIS: Patient Portal', privilege FROM privilege WHERE privilege IN (
  'Get Patients', 'Get People', 'Get Patient Identifiers', 'Get Encounters',
  'Get Visits', 'Get Observations', 'Get Conditions', 'Get Diagnoses',
  'Get Allergies',
  'Get Concepts', 'Get Providers', 'Get Locations');

INSERT IGNORE INTO role_privilege (role, privilege)
SELECT 'OpenHIS: HL7 Gateway', privilege FROM privilege WHERE privilege IN (
  'Get Patients', 'Get People', 'Get Patient Identifiers', 'Get Identifier Types',
  'Get Encounters', 'Get Visits', 'Get Visit Types', 'Get Encounter Types',
  'Get Encounter Roles', 'Get Observations', 'Get Concepts', 'Get Providers',
  'Get Locations', 'Add Patients', 'Edit Patients', 'Add People', 'Edit People',
  'Add Patient Identifiers', 'Edit Patient Identifiers', 'Add Encounters',
  'Edit Encounters', 'Add Visits', 'Edit Visits',
  -- OpenMRS and its bed and queue modules check these when a visit is opened or
  -- closed (closing a visit frees the bed), even on a site that uses no bed.
  'Get Visit Attribute Types', 'Get Beds', 'Get Admission Locations',
  'Get Queue Entries', 'Assign Beds', 'Edit Admission Locations');

INSERT IGNORE INTO role_privilege (role, privilege)
SELECT 'OpenHIS: RIS', privilege FROM privilege WHERE privilege IN (
  'Get Patients', 'Get People', 'Get Patient Identifiers', 'Get Orders',
  'Get Order Types', 'Get Care Settings', 'Get Encounters', 'Get Concepts',
  'Get Providers');

INSERT INTO person (gender, creator, date_created, uuid)
SELECT '', 1, NOW(), wanted.uuid FROM (
  SELECT 'c3d4e5f6-0000-4000-8000-000000000211' AS uuid
  UNION ALL SELECT 'c3d4e5f6-0000-4000-8000-000000000221'
  UNION ALL SELECT 'c3d4e5f6-0000-4000-8000-000000000231'
) AS wanted
WHERE NOT EXISTS (SELECT 1 FROM person p WHERE p.uuid = wanted.uuid);

INSERT INTO person_name (preferred, person_id, given_name, family_name,
                         creator, date_created, uuid)
SELECT 1, p.person_id, wanted.given, wanted.family, 1, NOW(), wanted.uuid FROM (
  SELECT 'c3d4e5f6-0000-4000-8000-000000000211' AS person, 'Patient' AS given,
         'Portal' AS family, 'c3d4e5f6-0000-4000-8000-000000000212' AS uuid
  UNION ALL
  SELECT 'c3d4e5f6-0000-4000-8000-000000000221', 'HL7', 'Gateway',
         'c3d4e5f6-0000-4000-8000-000000000222'
  UNION ALL
  SELECT 'c3d4e5f6-0000-4000-8000-000000000231', 'Radiology', 'RIS',
         'c3d4e5f6-0000-4000-8000-000000000232'
) AS wanted
JOIN person p ON p.uuid = wanted.person
WHERE NOT EXISTS (SELECT 1 FROM person_name n WHERE n.uuid = wanted.uuid);

INSERT INTO users (system_id, username, password, salt, creator,
                   date_created, person_id, retired, uuid)
SELECT wanted.client, CONCAT('service-account-', wanted.client),
       NULL, NULL, 1, NOW(), p.person_id, 0, wanted.uuid FROM (
  SELECT 'patient-portal-sa' AS client, 'c3d4e5f6-0000-4000-8000-000000000211' AS person,
         'c3d4e5f6-0000-4000-8000-000000000213' AS uuid
  UNION ALL
  SELECT 'hl7-sa', 'c3d4e5f6-0000-4000-8000-000000000221',
         'c3d4e5f6-0000-4000-8000-000000000223'
  UNION ALL
  SELECT 'ris-sa', 'c3d4e5f6-0000-4000-8000-000000000231',
         'c3d4e5f6-0000-4000-8000-000000000233'
) AS wanted
JOIN person p ON p.uuid = wanted.person
WHERE NOT EXISTS (
  SELECT 1 FROM users u WHERE u.username = CONCAT('service-account-', wanted.client));

INSERT IGNORE INTO user_role (user_id, role)
SELECT user_id, 'OpenHIS: Patient Portal' FROM users
WHERE username = 'service-account-patient-portal-sa'
UNION ALL
SELECT user_id, 'OpenHIS: HL7 Gateway' FROM users
WHERE username = 'service-account-hl7-sa'
UNION ALL
SELECT user_id, 'OpenHIS: RIS' FROM users
WHERE username = 'service-account-ris-sa';
