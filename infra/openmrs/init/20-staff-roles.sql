-- Rights of the staff (DEF-074).
--
-- At each sign-in the oauth2login module gives the user the OpenMRS roles that
-- have the name of one of the user's Keycloak roles, and only them
-- (openmrs.mapping.user.roles in oauth2.properties). So these roles have the
-- names of the Keycloak ones.
--
-- Do not make them inherit "Organizational: Doctor" and the like: through
-- "Privilege Level: High" these can manage users, roles and modules, so give
-- themselves every right.
--
-- Idempotent: applied by the openmrs-init one-shot container on every `up`.

INSERT INTO role (role, description, uuid)
SELECT * FROM (
  SELECT 'admin' AS role, 'Keycloak role admin: administers OpenMRS' AS description,
         'c3d4e5f6-0000-4000-8000-000000000301' AS uuid
  UNION ALL
  SELECT 'clinician', 'Keycloak role clinician: registers patients and keeps their record',
         'c3d4e5f6-0000-4000-8000-000000000302'
) AS wanted
WHERE NOT EXISTS (SELECT 1 FROM role r WHERE r.role = wanted.role);

-- OpenMRS lets "System Developer" do everything. Its web pages look at the name
-- of the role or at the list of privileges, hence the full list too.
INSERT IGNORE INTO role_role (parent_role, child_role)
SELECT role, 'admin' FROM role WHERE role = 'System Developer';

INSERT IGNORE INTO role_privilege (role, privilege)
SELECT 'admin', privilege FROM privilege;

INSERT IGNORE INTO role_privilege (role, privilege)
SELECT 'clinician', privilege FROM privilege WHERE privilege IN (
  -- registration
  'Get Patients', 'Add Patients', 'Edit Patients', 'Get People', 'Add People', 'Edit People',
  'Get Patient Identifiers', 'Add Patient Identifiers', 'Edit Patient Identifiers', 'Delete Patient Identifiers',
  'Add Relationships', 'Edit Relationships', 'Delete Relationships',
  -- record
  'Get Visits', 'Add Visits', 'Edit Visits', 'Delete Visits', 'Get Visit Types', 'Get Visit Attribute Types',
  'Get Encounters', 'Add Encounters', 'Edit Encounters', 'Delete Encounters', 'Get Encounter Roles',
  'Get Observations', 'Add Observations', 'Edit Observations', 'Delete Observations',
  'Get Notes', 'Edit Notes', 'Delete Notes',
  'Get Allergies', 'Add Allergies', 'Edit Allergies', 'Remove Allergies', 'Task: Modify Allergies',
  'Get Conditions', 'Edit Conditions', 'Delete Conditions',
  'Get Diagnoses', 'Edit Diagnoses', 'Delete Diagnoses', 'Get Diagnoses Attribute Types',
  'Get Problems', 'Add Problems', 'Edit Problems', 'Remove Problems',
  'Get Orders', 'Add Orders', 'Edit Orders', 'Delete Orders', 'Get Order Frequencies', 'Get Order Sets',
  'Get Order Set Attribute Types', 'Get Care Settings', 'View OrderTemplates', 'Get Medication Dispense',
  'Get Procedures', 'Get Procedure Types',
  'Get Programs', 'Get Patient Programs', 'Add Patient Programs', 'Edit Patient Programs', 'Delete Patient Programs',
  'View Attachments', 'Create Attachments', 'Get Forms', 'Form Entry', 'Test Flags',
  'App: attachments.attachments.page', 'App: Can generate a Visit Summary', 'App: Print encounter forms',
  'App: Can generate a Patient Identity Sticker',
  -- appointments, queues, wards, patient lists
  'View Appointments', 'View Appointment Services', 'Manage Appointments', 'Manage Own Appointments',
  'Reset Appointment Status', 'Appointments: Invite Providers', 'Create Teleconsultation',
  'Get Appointment Unavailability',
  'Get Queues', 'Get Queue Rooms', 'Get Queue Entries', 'Manage Queue Entries',
  'App: Service Queues Clinician', 'App: Service Queues Clerk',
  'app:adt', 'Get Beds', 'Get Bed Tags', 'Get Bed Type', 'Assign Beds', 'Get Admission Locations',
  'Edit Admission Locations',
  'View Cohorts In Cohort Module', 'Edit Cohorts In Cohort Module', 'Get Patient Cohorts',
  -- dictionary and staff names
  'Get Concepts', 'Get Concept Attribute Types', 'Get Concept Map Types', 'Get Concept Reference Terms',
  'Get Concept Sources', 'Get Location Attribute Types', 'Get Users', 'Get Providers', 'Get Provider Roles',
  'Get Provider Attribute Types');

-- OpenMRS refuses to save a user whose address it finds invalid (name@hospital.local),
-- so the roles would never change. Users who come from Keycloak (their system id is a
-- uuid) got the address from there; it is not copied any more.
UPDATE users SET email = NULL WHERE email IS NOT NULL
  AND system_id REGEXP '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$';
