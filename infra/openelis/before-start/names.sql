-- OpenELIS accepts only the letters of French in the names of patients and prescribers:
-- it refuses "José Íñiguez", "Nguyễn" and every name in Arabic, which then never reach the
-- laboratory (DEF-128). Every letter of every script, and digits ("Unknown 2"), are accepted
-- instead. OpenELIS reads this when it starts only. A site's own choice is left alone.
UPDATE clinlims.site_information
   SET value = '\p{L}\p{M}0-9 .,''’()/-', lastupdated = now()
 WHERE name IN ('firstNameCharset', 'lastNameCharset')
   AND value = '.''a-zàâçéèêëîïôûùüÿñæœ -';
