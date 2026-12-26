-- Replaces the public default password of the OpenELIS image (see openelis-init
-- in compose/profiles/laboratory.yml). A password changed since is left alone.
\set wanted `printf %s "$OPENELIS_PASSWORD"`
CREATE EXTENSION IF NOT EXISTS pgcrypto;
UPDATE clinlims.login_user
   SET password = crypt(:'wanted', gen_salt('bf', 12))
 WHERE login_name = 'admin'
   AND password = crypt('adminADMIN!', password);
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM clinlims.login_user WHERE login_name = 'admin') THEN
    RAISE EXCEPTION 'OpenELIS has no admin account yet: its password was not changed';
  END IF;
END $$;
