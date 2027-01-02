#!/bin/bash
set -e

# A new version of Odoo cannot read the database of an older one, and only says "Internal Server Error".
ask() { LC_ALL=C.UTF-8 PGPASSWORD=$PASSWORD psql -h "$HOST" -U "$USER" -Atc "$2" -d "$1"; }
until exists=$(ask postgres "SELECT 1 FROM pg_database WHERE datname = '$ODOO_DB'"); do sleep 2; done
if [ -n "$exists" ]; then
    version=$(ask "$ODOO_DB" "SELECT split_part(latest_version, '.', 1) FROM ir_module_module WHERE name = 'base'" || true)
    if [ -n "$version" ] && [ "$version" != "${ODOO_VERSION%%.*}" ]; then
        echo "The database of Odoo is still that of version $version. Run \`make upgrade-odoo\`, once." >&2
        sleep 30
        exit 1
    fi
fi

# Odoo reads its master password in its configuration file only. This password opens
# the pages that copy and delete the databases: it comes from .env (DEF-103).
(umask 077; { cat /etc/odoo/odoo.conf; echo "admin_passwd = $ODOO_MASTER_PASS"; } > /tmp/odoo.conf)
export ODOO_RC=/tmp/odoo.conf
exec /entrypoint.sh odoo
