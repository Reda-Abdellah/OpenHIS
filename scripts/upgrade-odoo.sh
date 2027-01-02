#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Converts the database of Odoo to the version that this release runs: 17 → 18 → 19.
#
# Usage:
#   make upgrade-odoo                       convert, a few minutes; Odoo is stopped meanwhile
#   bash scripts/upgrade-odoo.sh --delete-old     later: delete the database of before
#
# It works on a copy. When a step fails, the database of Odoo is as it was. Afterwards, that of
# before stays on the server under another name, closed, until --delete-old.
# Interrupted, even by a power cut: run it again, it starts over or does what is left.
# The conversion is the work of OpenUpgrade (OCA): infra/odoo/Dockerfile.upgrade.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

TARGET=19
declare -A OPENUPGRADE=(    # the commit of each version
    [18]=bf729ea9fa4c432ec629c2a1435e227fd1073d1a
    [19]=a40ddc1acbad232054a40433907d199a4f9e0e7d
)
# Dashboards of Odoo 17 that left the free edition: they only show what is elsewhere in Odoo.
GONE="'spreadsheet_dashboard_purchase_oca', 'spreadsheet_dashboard_purchase_stock_oca'"

COMPOSE=(docker compose -p openhis -f compose/base.yml -f compose/profiles/erp.yml)
DB="$(grep -s '^ODOO_DB=' .env | cut -d= -f2- || true)"; DB="${DB:-odoo}"
NEW="${DB}_new"
FILES=/var/lib/odoo/.local/share/Odoo/filestore

sql() { "${COMPOSE[@]}" exec -T odoo-db psql -U odoo -v ON_ERROR_STOP=1 -Atq -d "$1" -c "$2"; }
files() { docker run --rm -u root -v openhis_odoo-data:/var/lib/odoo --entrypoint sh odoo:$TARGET.0 -ec "$1"; }
fail() { echo "ERROR: $*" >&2; exit 1; }
version_of_odoo() { sql "$DB" "SELECT split_part(latest_version, '.', 1) FROM ir_module_module WHERE name = 'base'"; }

# The files follow the database: $1 is the version of before. Each step may have been done already.
move_files() {
    files "cd $FILES; [ -d ${DB}_$1 ] || mv $DB ${DB}_$1; chown -R odoo: /var/lib/odoo
           if [ -d $DB ]; then cp -a $NEW/. $DB; rm -rf $NEW; else mv $NEW $DB; fi"
    echo "Done. Now: make up-build. When all is well: bash scripts/upgrade-odoo.sh --delete-old"
}

exec 9< scripts/upgrade-odoo.sh
flock -n 9 || fail "a conversion is already running"

COMPOSE_IGNORE_ORPHANS=1 "${COMPOSE[@]}" up -d --wait odoo-db
version=$(version_of_odoo)
# Closed: that is how this script leaves it. Another database with such a name is not ours.
old=$(sql postgres "SELECT datname FROM pg_database WHERE datname IN ('${DB}_17', '${DB}_18') AND NOT datallowconn")

if [[ "$version" == "$TARGET" && -n "$old" ]] && files "test -d $FILES/$NEW"; then
    echo "The conversion was interrupted at its end. Doing what is left…"
    "${COMPOSE[@]}" stop odoo 2> /dev/null
    move_files "${old##*_}"
    exit 0
fi

if [[ "${1:-}" == --delete-old ]]; then
    [[ -n "$old" ]] || fail "there is no database of before"
    [[ "$version" == "$TARGET" ]] || fail "Odoo is not converted: $old may be the only good database"
    sql postgres "DROP DATABASE \"$old\""
    files "rm -rf $FILES/$old"
    echo "Deleted: $old"
    exit 0
fi

[[ "$version" != "$TARGET" ]] || { echo "The database of Odoo is already that of version $TARGET."; exit 0; }
[[ "$version" == 17 || "$version" == 18 ]] || fail "cannot convert version '$version' of Odoo"
[[ -z "$(sql postgres "SELECT 1 FROM pg_database WHERE datname = '${DB}_$version'")" ]] \
    || fail "the conversion needs the name ${DB}_$version, and a database has it. Look at what it is, then rename it."

for ((v = version + 1; v <= TARGET; v++)); do
    echo "Preparing the conversion to Odoo $v…"
    docker build -q -t "openhis-odoo-upgrade:$v" --build-arg "ODOO=$v.0" --build-arg "OPENUPGRADE=${OPENUPGRADE[$v]}" \
        -f infra/odoo/Dockerfile.upgrade infra/odoo > /dev/null
done

echo "Stopping Odoo, and copying its database…"
"${COMPOSE[@]}" stop odoo 2> /dev/null
failed() {
    # In this order: once the copy is deleted, it cannot take the place of the database any more.
    if sql postgres "DROP DATABASE IF EXISTS \"$NEW\" WITH (FORCE)" && [[ "$(version_of_odoo)" == "$version" ]]; then
        files "rm -rf $FILES/$NEW" || true
        echo "ERROR: Odoo was not converted. Its database is as before: with the release of before, \`make up\` starts it." >&2
    else
        echo "ERROR: the conversion was interrupted. Run \`make upgrade-odoo\` again, before anything else." >&2
    fi
}
trap failed EXIT
sql postgres "DROP DATABASE IF EXISTS \"$NEW\" WITH (FORCE)"
sql postgres "CREATE DATABASE \"$NEW\" TEMPLATE \"$DB\""
# The account of Odoo has another number in the images since 18.
files "rm -rf $FILES/$NEW; mkdir -p $FILES/$DB; cp -a $FILES/$DB $FILES/$NEW; chown -R odoo: $FILES/$NEW; chmod a+x /var/lib/odoo/.local /var/lib/odoo/.local/share /var/lib/odoo/.local/share/Odoo $FILES"

network=$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' "$("${COMPOSE[@]}" ps -q odoo-db)")
password="$(grep -s '^ODOO_DB_PASSWORD=' .env | cut -d= -f2- || true)"; export PASSWORD="${password:-odoo}"
logs=$(mktemp -d -t openhis-upgrade-odoo.XXXX)
odoo() {    # <log> <image> <arguments>
    docker run --rm --network "$network" -e HOST=odoo-db -e USER=odoo -e PASSWORD -v openhis_odoo-data:/var/lib/odoo \
        -v "$PWD/infra/odoo/odoo.conf:/etc/odoo/odoo.conf:ro" -v "$PWD/infra/odoo/addons:/mnt/extra-addons:ro" \
        "$2" odoo -d "$NEW" --stop-after-init --no-http "${@:3}" > "$1" 2>&1 || { tail -5 "$1" >&2; exit 1; }
}
for ((v = version + 1; v <= TARGET; v++)); do
    log="$logs/$v.log"
    echo "Converting to Odoo $v… ($log)"
    odoo "$log" "openhis-odoo-upgrade:$v" --load=base,web,openupgrade_framework --addons-path=/openupgrade \
        --upgrade-path=/openupgrade/openupgrade_scripts/scripts -u all
    missing=$(sql "$NEW" "SELECT string_agg(name, ', ') FROM ir_module_module
                          WHERE state IN ('to upgrade', 'to install', 'to remove') AND name NOT IN ($GONE)")
    [[ -z "$missing" ]] || fail "Odoo $v does not have these apps of yours: $missing. Uninstall them in Odoo first."
done
sql "$NEW" "UPDATE ir_module_module SET state = 'uninstalled' WHERE name IN ($GONE)"

# Without this module, Odoo lets in everybody who has an account, whatever their Keycloak roles.
odoo "$logs/openhis_auth.log" "odoo:$TARGET.0" -i openhis_auth
[[ "$(sql "$NEW" "SELECT state FROM ir_module_module WHERE name = 'openhis_auth'")" == installed ]] \
    || fail "the sign-in module is not installed: see $logs/openhis_auth.log"

# One call, so one transaction: all three or none. ALLOW_CONNECTIONS: and Odoo does not see it.
sql postgres "ALTER DATABASE \"$DB\" RENAME TO \"${DB}_$version\";
              ALTER DATABASE \"${DB}_$version\" ALLOW_CONNECTIONS false;
              ALTER DATABASE \"$NEW\" RENAME TO \"$DB\""
move_files "$version"
trap - EXIT
