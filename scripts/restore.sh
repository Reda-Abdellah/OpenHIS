#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# OpenHIS restore tool — symmetric counterpart of scripts/backup.sh.
#
# Usage:
#   bash scripts/restore.sh [--dry-run] [--yes] [--all-profiles] <backup-dir>
#
# Steps:
#   1. verify every artifact against SHA256SUMS (refuses to restore on
#      mismatch — even in --dry-run)
#   2. loud confirmation prompt (type RESTORE; --yes skips it for automation)
#   3. on a new machine, take .env and the certificate from the backup, and
#      render the configuration files; then
#      docker compose down (affected services = whole stack, volumes kept)
#   4. restore volume tars (volumes/ + cold/) into the named volumes via a
#      throwaway alpine container — redis-data is restored BEFORE redis starts
#   5. copy SQLite artifacts back into their volumes
#   6. start only the DB containers (up -d --wait → healthchecks), then
#      load the dumps. The volumes of these databases are recreated first:
#      nothing of what was there stays, passwords included
#   7. restart the full stack and print the post-restore checklist
#
# When a cold/ raw tar exists for a DB volume (pg-data, openelis-pg, odoo-pg,
# openmrs-mysql) the physical restore wins and the logical restore for that
# engine is skipped.
#
# Flags:
#   --dry-run       print the exact command plan, execute nothing destructive
#   --yes           skip the confirmation prompt (automation)
#   --all-profiles  use every compose/profiles/*.yml (ignore env)
#   --backup-env    replace the .env of this machine by the one of the backup
#
# Profiles: respects $OPENHIS_PROFILES (environment, then .env), same as the
# Makefile. Credentials are resolved INSIDE the containers (set by compose
# from .env) — nothing is hardcoded. compose/overrides/ci.yml is never used.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

usage() {
    grep '^#' "$0" | sed -n '2,35p' | sed 's/^# \{0,1\}//'
}

# ── Flags + positional backup dir ─────────────────────────────────────────────
DRY_RUN=0
ASSUME_YES=0
ALL_PROFILES=0
BACKUP_ENV=0
BACKUP_PATH=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)      DRY_RUN=1 ;;
        --yes)          ASSUME_YES=1 ;;
        --all-profiles) ALL_PROFILES=1 ;;
        --backup-env)   BACKUP_ENV=1 ;;
        -h|--help)      usage; exit 0 ;;
        -*) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
        *)
            if [[ -n "$BACKUP_PATH" ]]; then
                echo "ERROR: exactly one backup directory expected" >&2; exit 2
            fi
            BACKUP_PATH="$1"
            ;;
    esac
    shift
done

if [[ -z "$BACKUP_PATH" ]]; then
    echo "ERROR: missing backup directory argument" >&2
    usage >&2
    exit 2
fi
if [[ ! -d "$BACKUP_PATH" ]]; then
    echo "ERROR: backup directory not found: ${BACKUP_PATH}" >&2
    exit 2
fi
BACKUP_ABS="$(cd "$BACKUP_PATH" && pwd)"
if [[ ! -f "${BACKUP_ABS}/manifest.json" || ! -f "${BACKUP_ABS}/SHA256SUMS" ]]; then
    echo "ERROR: ${BACKUP_ABS} is not an OpenHIS backup (manifest.json / SHA256SUMS missing)" >&2
    exit 2
fi

# ── 1. Verify checksums (always executed — read-only) ────────────────────────
echo "Verifying artifact checksums against ${BACKUP_ABS}/SHA256SUMS ..."
if ! (cd "$BACKUP_ABS" && sha256sum --check --quiet SHA256SUMS); then
    echo "ERROR: artifact sha256 checksum verification FAILED — refusing to restore" >&2
    exit 1
fi
echo "Checksums OK."

# ── Which .env ────────────────────────────────────────────────────────────────
# The databases of the backup have its passwords and its client secrets.
ENV_FILE=.env
_saved_env="${BACKUP_ABS}/config/.env"
if [[ -f "$_saved_env" ]]; then
    if [[ ! -f .env ]] || (( BACKUP_ENV )) && ! cmp -s .env "$_saved_env"; then
        ENV_FILE="$_saved_env"
    else
        _secrets() { grep -E '^[A-Z0-9_]*(PASS|SECRET|USER)[A-Z0-9_]*=' "$1" | LC_ALL=C sort; }
        _others="$(LC_ALL=C comm -3 <(_secrets .env) <(_secrets "$_saved_env") \
                   | tr -d '\t' | cut -d= -f1 | sort -u | tr '\n' ' ')"
        if [[ -n "$_others" ]]; then
            echo "ERROR: the .env of this machine does not have the passwords of the backup: ${_others}" >&2
            echo "       Add --backup-env to replace it; it is kept as .env.before-restore.backup." >&2
            exit 1
        fi
    fi
elif [[ ! -f .env ]]; then
    echo "ERROR: no .env here, nor in this backup (made by version 0.7 or older): copy the one" >&2
    echo "       of the site first. The databases cannot be opened without its passwords." >&2
    exit 1
fi

# ── Profile resolution (mirrors the Makefile) ────────────────────────────────
if (( ALL_PROFILES )); then
    PROFILES=""
    for _f in compose/profiles/*.yml; do
        _p="$(basename "$_f" .yml)"
        PROFILES="${PROFILES:+${PROFILES},}${_p}"
    done
else
    # Set and empty means `base` alone; set nowhere, every profile.
    _line="$(grep -s '^OPENHIS_PROFILES=' "$ENV_FILE" || echo '=emr,laboratory,erp,imaging,analytics')"
    PROFILES="${OPENHIS_PROFILES-${_line#*=}}"
fi

COMPOSE=(docker compose -p openhis -f compose/base.yml)
IFS=',' read -r -a _profile_list <<< "$PROFILES"
for _p in "${_profile_list[@]}"; do
    [[ -z "$_p" ]] && continue
    if [[ ! -f "compose/profiles/${_p}.yml" ]]; then
        echo "ERROR: unknown profile '${_p}' (no compose/profiles/${_p}.yml)" >&2
        exit 2
    fi
    COMPOSE+=(-f "compose/profiles/${_p}.yml")
done

profile_active() {
    [[ ",${PROFILES}," == *",$1,"* ]]
}

# ── Execution wrappers (--dry-run prints the exact command, runs nothing) ────
note() { printf '# %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }

run() {
    if (( DRY_RUN )); then
        printf '+ %s\n' "$(printf '%q ' "$@")"
        return 0
    fi
    "$@"
}

run_from() {  # run_from <infile> <cmd...>   — cmd's stdin comes from <infile>
    local infile="$1"; shift
    if (( DRY_RUN )); then
        printf '+ %s< %q\n' "$(printf '%q ' "$@")" "$infile"
        return 0
    fi
    "$@" < "$infile"
}

# Volumes are normally still present after `compose down` (no -v). On a fresh
# host, recreate them with compose's labels so `up` accepts them afterwards.
ensure_volume() {
    local vol="$1"
    if (( DRY_RUN )); then
        note "ensure volume openhis_${vol} exists (docker volume create" \
             "--label com.docker.compose.project=openhis" \
             "--label com.docker.compose.volume=${vol} openhis_${vol})"
        return 0
    fi
    docker volume inspect "openhis_${vol}" >/dev/null 2>&1 && return 0
    docker volume create \
        --label "com.docker.compose.project=openhis" \
        --label "com.docker.compose.volume=${vol}" \
        "openhis_${vol}" >/dev/null
}

cold_has() {
    [[ -f "${BACKUP_ABS}/cold/$1.tgz" ]]
}

# ── A backup of version 0.8.2 or older leaves out a database that was stopped (DEF-133) ──
tell_if_missing() {  # tell_if_missing <name> <volume> <files of the dump>
    cold_has "$2" || compgen -G "${BACKUP_ABS}/db/$3" >/dev/null ||
        warn "no copy of $1 in this backup: what it has here stays as it is, next to older data"
}
tell_if_missing "PostgreSQL (MPI, Keycloak, Orthanc)" pg-data "postgres/*.dump"
! profile_active laboratory || tell_if_missing OpenELIS openelis-pg openelis/clinlims.dump
! profile_active emr || tell_if_missing OpenMRS openmrs-mysql openmrs/openmrs.sql
! profile_active erp || tell_if_missing Odoo odoo-pg "odoo/*.dump"

# ── 2. Loud confirmation ──────────────────────────────────────────────────────
if (( ! DRY_RUN && ! ASSUME_YES )); then
    cat >&2 <<EOF

  !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
  !!  DESTRUCTIVE OPERATION                                           !!
  !!                                                                  !!
  !!  This will STOP the OpenHIS stack and OVERWRITE its databases    !!
  !!  and data volumes with the contents of:                          !!
  !!      ${BACKUP_ABS}
  !!                                                                  !!
  !!  Everything written since that backup will be LOST.              !!
  !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!

EOF
    read -r -p "Type RESTORE to continue: " _reply
    if [[ "$_reply" != "RESTORE" ]]; then
        echo "Aborted — nothing was changed."
        exit 1
    fi
fi

echo "OpenHIS restore ← ${BACKUP_ABS}  (profiles: ${PROFILES})"
(( DRY_RUN )) && note "DRY RUN — printing the command plan, executing nothing"

# ── 3. Settings of the site, then stop the stack (volumes are kept) ──────────
if [[ "$ENV_FILE" != .env ]]; then
    [[ ! -f .env ]] || run cp -p .env .env.before-restore.backup
    run install -m 600 "$ENV_FILE" .env
fi
for _f in tls.crt tls.key; do
    if [[ ! -f "infra/ssl/${_f}" && -f "${BACKUP_ABS}/config/${_f}" ]]; then
        run install -D -m 600 "${BACKUP_ABS}/config/${_f}" "infra/ssl/${_f}"
    fi
done
if [[ "$ENV_FILE" != .env || ! -f infra/keycloak/openhis-realm.json ]]; then
    note "the configuration files that are made from .env"
    for _cmd in render-infra "nginx --no-reload"; do
        # shellcheck disable=SC2086  # an option for the second one
        if ! run python platform/opm.py $_cmd; then
            rm -f infra/keycloak/openhis-realm.json   # so that the next try makes them again
            echo "ERROR: opm ${_cmd} failed. Nothing is restored yet. Install opm (docs/quickstart.md)," >&2
            echo "       activate its environment, and run this command again." >&2
            exit 1
        fi
    done
fi

run "${COMPOSE[@]}" down

shopt -s nullglob

# ── 4. Volume tars (volumes/ + cold/) — restored while everything is down ────
#      redis-data is restored here, i.e. strictly before redis starts again.
for _tar in "${BACKUP_ABS}"/volumes/*.tgz "${BACKUP_ABS}"/cold/*.tgz; do
    _vol="$(basename "$_tar" .tgz)"
    _dir="$(dirname "$_tar")"
    ensure_volume "$_vol"
    run docker run --rm \
        -v "openhis_${_vol}:/dst" \
        -v "${_dir}:/src:ro" \
        alpine sh -c "find /dst -mindepth 1 -delete && tar xzf '/src/${_vol}.tgz' -C /dst"
done

# ── 5. SQLite artifacts (sqlite/<volume>__<dbfile>) ───────────────────────────
for _f in "${BACKUP_ABS}"/sqlite/*; do
    _base="$(basename "$_f")"
    _vol="${_base%%__*}"
    _db="${_base#*__}"
    ensure_volume "$_vol"
    run docker run --rm \
        -v "openhis_${_vol}:/data" \
        -v "${BACKUP_ABS}/sqlite:/src:ro" \
        alpine sh -c "rm -f '/data/${_db}' '/data/${_db}-wal' '/data/${_db}-shm' && cp '/src/${_base}' '/data/${_db}'"
done

# ── 6. Logical DB restores (skipped where a cold/ raw tar already won) ───────
DB_SERVICES=()
DB_VOLUMES=()

restore_postgres_core=0
if compgen -G "${BACKUP_ABS}/db/postgres/*" >/dev/null; then
    if cold_has pg-data; then
        note "db/postgres logical dumps skipped — cold/pg-data.tgz was restored physically"
    else
        restore_postgres_core=1
        DB_SERVICES+=(postgres); DB_VOLUMES+=(openhis_pg-data)
    fi
fi

restore_openelis=0
if [[ -f "${BACKUP_ABS}/db/openelis/clinlims.dump" ]]; then
    if cold_has openelis-pg; then
        note "db/openelis logical dump skipped — cold/openelis-pg.tgz was restored physically"
    elif ! profile_active laboratory; then
        warn "clinlims dump present but the laboratory profile is not active — skipping" \
             "(enable the profile and re-run restore to apply it)"
    else
        restore_openelis=1
        DB_SERVICES+=(openelis-db); DB_VOLUMES+=(openhis_openelis-pg)
    fi
fi

restore_odoo=0
if compgen -G "${BACKUP_ABS}/db/odoo/*.dump" >/dev/null; then
    if cold_has odoo-pg; then
        note "db/odoo logical dump skipped — cold/odoo-pg.tgz was restored physically"
    elif ! profile_active erp; then
        warn "odoo dump present but the erp profile is not active — skipping" \
             "(enable the profile and re-run restore to apply it)"
    else
        restore_odoo=1
        DB_SERVICES+=(odoo-db); DB_VOLUMES+=(openhis_odoo-pg)
    fi
fi

restore_openmrs=0
if [[ -f "${BACKUP_ABS}/db/openmrs/openmrs.sql" ]]; then
    if cold_has openmrs-mysql; then
        note "db/openmrs logical dump skipped — cold/openmrs-mysql.tgz was restored physically"
    elif ! profile_active emr; then
        warn "openmrs dump present but the emr profile is not active — skipping" \
             "(enable the profile and re-run restore to apply it)"
    else
        restore_openmrs=1
        DB_SERVICES+=(openmrs-db); DB_VOLUMES+=(openhis_openmrs-mysql)
    fi
fi

if (( ${#DB_SERVICES[@]} )); then
    run docker volume rm -f "${DB_VOLUMES[@]}"
    note "starting database containers only, waiting on their healthchecks"
    run "${COMPOSE[@]}" up -d --wait "${DB_SERVICES[@]}"
fi

FAILED=()

# The first start of a database container is done in a server without network,
# which already passes some of the healthchecks: wait for the real one.
# shellcheck disable=SC2016  # these variables expand inside the containers
PG_READY='until pg_isready -q -h 127.0.0.1; do sleep 1; done; '
# shellcheck disable=SC2016
MYSQL_READY='export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"
    until mysqladmin -s -u root -h 127.0.0.1 ping >/dev/null 2>&1; do sleep 1; done; '

load() {  # load <service> <file> <command in the container>
    run_from "$2" "${COMPOSE[@]}" exec -T "$1" sh -c "$3" || FAILED+=("$(basename "$2")")
}

pg_load() {  # pg_load <service> <dump>: the database as it was, owner included
    # shellcheck disable=SC2016
    load "$1" "$2" "$PG_READY"'exec pg_restore --clean --if-exists --create --exit-on-error -U "$POSTGRES_USER" -d template1'
}

if (( restore_postgres_core )); then
    if [[ -f "${BACKUP_ABS}/db/postgres/globals.sql" ]]; then
        note "the accounts of the database: 'role ... already exists' is normal here"
        # shellcheck disable=SC2016
        load postgres "${BACKUP_ABS}/db/postgres/globals.sql" \
            "$PG_READY"'exec psql -q -U "$POSTGRES_USER" -d postgres'
    fi
    for _dump in "${BACKUP_ABS}"/db/postgres/*.dump; do
        pg_load postgres "$_dump"
    done
fi

if (( restore_openelis )); then
    pg_load openelis-db "${BACKUP_ABS}/db/openelis/clinlims.dump"
fi

if (( restore_odoo )); then
    for _dump in "${BACKUP_ABS}"/db/odoo/*.dump; do
        pg_load odoo-db "$_dump"
    done
fi

if (( restore_openmrs )); then
    load openmrs-db "${BACKUP_ABS}/db/openmrs/openmrs.sql" "$MYSQL_READY"'exec mysql -u root openmrs'
fi

if (( ${#FAILED[@]} )); then
    echo "ERROR: not restored: ${FAILED[*]}. The reason is above. The applications are not" >&2
    echo "       started, so that nobody works on half of the data. Run this command again." >&2
    exit 1
fi

# ── 7. Restart the full stack ─────────────────────────────────────────────────
run "${COMPOSE[@]}" up -d

cat <<EOF

Restore complete. Post-restore checklist:
  1. make health                       — wait until every container is healthy
  2. If the backup was taken with --skip-rebuildable, OpenELIS rebuilds the
     Lucene index on first use (first searches may be slow).
  3. Orthanc: index (postgres pg_dump) and pixel data (orthanc-data) were
     restored from the same backup window — spot-check a study in OHIF.
  4. The accounts are back with the databases. The keycloak/ export, if present,
     is a copy to read: do not import it.
EOF
