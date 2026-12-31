#!/bin/bash
# Odoo reads its master password in its configuration file only. This password opens
# the pages that copy and delete the databases: it comes from .env (DEF-103).
set -e
(umask 077; { cat /etc/odoo/odoo.conf; echo "admin_passwd = $ODOO_MASTER_PASS"; } > /tmp/odoo.conf)
export ODOO_RC=/tmp/odoo.conf
exec /entrypoint.sh odoo
