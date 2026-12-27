-- The patient form of OpenELIS does not show the "ST" number, and empties it when
-- it is saved. The hub writes there the id that the patient has in OpenMRS: without
-- it, the results of the patient never go back (DEF-083).
CREATE OR REPLACE FUNCTION clinlims.keep_openmrs_link() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF coalesce(NEW.identity_data, '') = '' AND NEW.identity_type_id =
     (SELECT id FROM clinlims.patient_identity_type WHERE identity_type = 'ST') THEN
    NEW.identity_data := OLD.identity_data;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS keep_openmrs_link ON clinlims.patient_identity;
CREATE TRIGGER keep_openmrs_link BEFORE UPDATE ON clinlims.patient_identity
  FOR EACH ROW EXECUTE FUNCTION clinlims.keep_openmrs_link();
