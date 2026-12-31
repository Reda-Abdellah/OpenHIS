-- OpenELIS keeps a patient sent by the hub and the person to contact as one record:
-- whoever fills in this contact renames the patient, and a corrected name is lost
-- (DEF-113). Each contact gets a record of its own, empty until someone fills it in.
CREATE OR REPLACE FUNCTION clinlims.contact_is_not_the_patient() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM clinlims.patient WHERE id = NEW.patient_id AND person_id = NEW.person_id) THEN
    IF TG_OP = 'UPDATE' AND OLD.person_id <> NEW.person_id THEN
      NEW.person_id := OLD.person_id;
    ELSE
      NEW.person_id := nextval('clinlims.person_seq');
      INSERT INTO clinlims.person (id, lastupdated) VALUES (NEW.person_id, now());
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS contact_is_not_the_patient ON clinlims.patient_contact;
CREATE TRIGGER contact_is_not_the_patient BEFORE INSERT OR UPDATE ON clinlims.patient_contact
  FOR EACH ROW EXECUTE FUNCTION clinlims.contact_is_not_the_patient();

-- The patients already there: the trigger does the work.
UPDATE clinlims.patient_contact c SET person_id = c.person_id
  FROM clinlims.patient p WHERE p.id = c.patient_id AND p.person_id = c.person_id;
