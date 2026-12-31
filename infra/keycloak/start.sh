#!/bin/bash
# Starts Keycloak. Up to version 0.7 it kept the accounts in a file of the volume
# keycloak-data (H2 database): the first start copies them to PostgreSQL, then
# renames the folder of that file. Stopped in the middle, it begins again.
set -euo pipefail

old=/opt/keycloak/data/h2
if [ -f "$old/keycloakdb.mv.db" ]; then
    echo "Moving the accounts from $old to PostgreSQL"
    work="$(mktemp -d)"
    cp "$old/keycloakdb.mv.db" "$work"      # reading it with this version changes it
    export KC_SPI_CONNECTIONS_JPA__QUARKUS__MIGRATION_STRATEGY=update
    # sa / password: what Keycloak 24 used for its file.
    KC_DB=dev-file KC_DB_URL="jdbc:h2:file:$work/keycloakdb;NON_KEYWORDS=VALUE" \
        KC_DB_USERNAME=sa KC_DB_PASSWORD=password \
        /opt/keycloak/bin/kc.sh export --dir "$work/realms" --users realm_file
    # Without this scope, version 26 refuses the admin service: no user could be deactivated.
    sed -i '/"clientId" : "openhis-platform"/,/"defaultClientScopes"/ s/"defaultClientScopes" : \[/& "kc-admin-api",/' \
        "$work/realms/openhis-realm.json"
    # The administrator of the console is one of the accounts: do not create another.
    env -u KC_BOOTSTRAP_ADMIN_USERNAME -u KC_BOOTSTRAP_ADMIN_PASSWORD \
        /opt/keycloak/bin/kc.sh import --dir "$work/realms" --override true
    unset KC_SPI_CONNECTIONS_JPA__QUARKUS__MIGRATION_STRATEGY
    rm -rf "$work" "$old-moved"
    mv "$old" "$old-moved"
    echo "Accounts moved; the old file is kept in $old-moved"
fi

exec /opt/keycloak/bin/kc.sh "$@"
