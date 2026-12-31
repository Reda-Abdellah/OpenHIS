#!/bin/bash
# Starts Keycloak. Up to version 0.7 it kept the accounts in a file of the volume
# keycloak-data (H2 database): the first start copies them to PostgreSQL, then
# renames the folder of that file. Stopped in the middle, it begins again.
set -euo pipefail

old=/opt/keycloak/data/h2
if [ -f "$old/keycloakdb.mv.db" ]; then
    echo "Moving the accounts from $old to PostgreSQL"
    copy="$(mktemp -d)"
    env -u KC_DB -u KC_DB_URL -u KC_DB_USERNAME -u KC_DB_PASSWORD \
        /opt/keycloak/bin/kc.sh export --dir "$copy" --users realm_file
    /opt/keycloak/bin/kc.sh import --dir "$copy" --override true
    rm -rf "$copy" "$old-moved"
    mv "$old" "$old-moved"
    echo "Accounts moved; the old file is kept in $old-moved"
fi

exec /opt/keycloak/bin/kc.sh "$@"
