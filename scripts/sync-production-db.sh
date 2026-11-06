#!/usr/bin/env bash
# Replace the local working database with a fresh read-only copy of production.
#
# Default target: DATABASE_URL from the repo root .env. That database must be
# the local working database `gadgeto` (the one backend, Celery, and the app use).
# Pass --test-db to use TEST_DATABASE_URL and database `gadgeto_test` instead.
#
# Before the target schema is dropped, the script writes a full custom-format
# backup to <repo>/backups/<db>_pre_sync_<YYYY-MM-DD_HHMMSS>.dump and validates
# it with pg_restore --list. A failed or empty backup aborts with the target
# database unchanged. Older backup files are never deleted.
#
# Production is only read (pg_dump over SSH). The dump is not stored on the server.
#
# Run:
#   ./scripts/sync-production-db.sh --yes
#   GADGETO_SYNC_CONFIRM=yes ./scripts/sync-production-db.sh
#   ./scripts/sync-production-db.sh --yes --test-db
#
# SSH: BatchMode by default. Set GADGETO_SYNC_SSH_INTERACTIVE=yes to allow a
# password prompt (two connections: verify + pg_dump).

set -euo pipefail
export LC_ALL=C

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL_ENV="${GADGETO_LOCAL_ENV:-$ROOT/.env}"
BACKUP_DIR="${GADGETO_BACKUP_DIR:-$ROOT/backups}"

PROD_HOST=192.168.1.107
PROD_VOL=a9c6lsvaa2yg7okpn865mrrh_postgres-data
PROD_DB=gadgeto
PROD_USER=gadgeto

usage() {
  cat <<'EOF'
Usage: scripts/sync-production-db.sh --yes [--test-db]

Replace a local database with a read-only production dump.
Default target is DATABASE_URL and must be local database gadgeto.
--test-db targets TEST_DATABASE_URL and must be local database gadgeto_test.

A full pg_dump -Fc backup of the target is written to backups/ and checked
with pg_restore --list before the target schema is dropped. Existing backup
files are kept.

  --yes       confirm replacing the target database
  --test-db   sync into gadgeto_test (TEST_DATABASE_URL) instead of gadgeto
  -h, --help  show this help
EOF
}

read_env_value() {
  local key=$1 file=$2 line=""
  line="$(grep -E "^${key}=" "$file" 2>/dev/null | head -1 || true)"
  if [[ -z "$line" ]]; then
    printf ''
    return 0
  fi
  sed 's/^[^=]*=//' <<<"$line" | tr -d '\r' | sed 's/^"//;s/"$//'
}

validate_prod_ssh() {
  local target=$1
  if [[ -z "$target" ]]; then
    echo "ERROR: GADGETO_PROD_SSH is not set." >&2
    echo "Add to $LOCAL_ENV (see .env.example):" >&2
    echo "  GADGETO_PROD_SSH=your_ssh_user@${PROD_HOST}" >&2
    echo "Or export GADGETO_PROD_SSH in the shell (overrides .env)." >&2
    exit 1
  fi
  if [[ "$target" == *@*@* ]] || [[ "$target" != *@* ]]; then
    echo "ERROR: GADGETO_PROD_SSH must look like user@${PROD_HOST}, got invalid format." >&2
    exit 1
  fi
  local user="${target%@*}"
  local host="${target#*@}"
  if [[ -z "$user" || -z "$host" || "$user" == *@* ]]; then
    echo "ERROR: GADGETO_PROD_SSH must look like user@${PROD_HOST}, got '$target'." >&2
    exit 1
  fi
  if [[ "$host" != "$PROD_HOST" ]]; then
    echo "ERROR: GADGETO_PROD_SSH host must be ${PROD_HOST}, got '${host}'." >&2
    exit 1
  fi
  if [[ "$target" == *your_ssh_user* ]]; then
    echo "ERROR: replace placeholder 'your_ssh_user' in GADGETO_PROD_SSH with your SSH login." >&2
    exit 1
  fi
}

YES=0
TEST_DB=0
if [[ $# -gt 0 ]]; then
  for arg in "$@"; do
    case "$arg" in
      --yes) YES=1 ;;
      --test-db) TEST_DB=1 ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        echo "Unknown argument: $arg (use --yes, --test-db, or --help)" >&2
        usage >&2
        exit 2
        ;;
    esac
  done
fi
if [[ "${GADGETO_SYNC_CONFIRM:-}" == "yes" ]]; then
  YES=1
fi

if [[ "$TEST_DB" -eq 1 ]]; then
  TARGET_LABEL="gadgeto_test"
  URL_KEY="TEST_DATABASE_URL"
else
  TARGET_LABEL="gadgeto"
  URL_KEY="DATABASE_URL"
fi

if [[ "$YES" -ne 1 ]]; then
  echo "Refusing to run without confirmation." >&2
  echo "This will back up local database '${TARGET_LABEL}', then RESET its public schema and replace all of its data with production." >&2
  echo "Run:  $0 --yes" >&2
  if [[ "$TEST_DB" -eq 1 ]]; then
    echo "Test-database mode stays on only when you also pass --test-db." >&2
  fi
  exit 2
fi

if [[ ! -f "$LOCAL_ENV" ]]; then
  echo "ERROR: missing $LOCAL_ENV — create it from .env.example." >&2
  exit 1
fi

if [[ -z "${GADGETO_PROD_SSH:-}" ]]; then
  GADGETO_PROD_SSH="$(read_env_value GADGETO_PROD_SSH "$LOCAL_ENV")"
fi
validate_prod_ssh "$GADGETO_PROD_SSH"

if [[ -z "${GADGETO_SYNC_SSH_INTERACTIVE:-}" ]]; then
  GADGETO_SYNC_SSH_INTERACTIVE="$(read_env_value GADGETO_SYNC_SSH_INTERACTIVE "$LOCAL_ENV")"
fi
SSH_BATCH=( -o BatchMode=yes )
if [[ "${GADGETO_SYNC_SSH_INTERACTIVE:-}" == "yes" ]]; then
  SSH_BATCH=()
  echo "NOTE: GADGETO_SYNC_SSH_INTERACTIVE=yes — SSH may prompt for password (2 connections)." >&2
fi

TARGET_URL="$(read_env_value "$URL_KEY" "$LOCAL_ENV")"
if [[ -z "$TARGET_URL" ]]; then
  echo "ERROR: ${URL_KEY} not set in $LOCAL_ENV" >&2
  if [[ "$TEST_DB" -eq 1 ]]; then
    echo "  TEST_DATABASE_URL=postgresql+asyncpg://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test" >&2
  else
    echo "  DATABASE_URL=postgresql+asyncpg://gadgeto:gadgeto@localhost:5432/gadgeto" >&2
  fi
  exit 1
fi

parse_database_url() {
  GADGETO_SYNC_DB_URL="$1" python3 <<'PY'
import json, os, sys
from urllib.parse import urlparse, unquote

raw = os.environ["GADGETO_SYNC_DB_URL"].strip()
if raw.startswith("postgresql+asyncpg://"):
    raw = "postgresql://" + raw[len("postgresql+asyncpg://") :]
elif raw.startswith("postgresql://"):
    pass
else:
    sys.stderr.write("ERROR: database URL must use postgresql:// or postgresql+asyncpg://\n")
    sys.exit(1)

parsed = urlparse(raw)
if not parsed.hostname or not parsed.path:
    sys.stderr.write("ERROR: invalid database URL\n")
    sys.exit(1)

db = unquote(parsed.path.lstrip("/").split("?")[0] or "")
user = unquote(parsed.username or "")
password = unquote(parsed.password or "")
host = parsed.hostname
port = parsed.port if parsed.port is not None else 5432

print(json.dumps({"host": host, "port": port, "user": user, "password": password, "database": db}))
PY
}

json_field() {
  python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

DB_JSON="$(parse_database_url "$TARGET_URL")" || exit 1
PGHOST="$(json_field host <<< "$DB_JSON")"
PGPORT="$(json_field port <<< "$DB_JSON")"
PGUSER="$(json_field user <<< "$DB_JSON")"
PGPASSWORD="$(json_field password <<< "$DB_JSON")"
PGDATABASE="$(json_field database <<< "$DB_JSON")"

assert_local_target() {
  local h=$1 p=$2 d=$3 expected=$4
  if [[ "$d" != "$expected" ]]; then
    echo "ERROR: ${URL_KEY} must target database '${expected}', got '${d}'." >&2
    if [[ "$expected" == "gadgeto" ]]; then
      echo "Default sync writes to the local working database gadgeto (DATABASE_URL)." >&2
      echo "Pass --test-db to sync TEST_DATABASE_URL into gadgeto_test instead." >&2
    fi
    exit 1
  fi
  case "$h" in
    localhost|127.0.0.1|::1) ;;
    *)
      echo "ERROR: ${URL_KEY} host must be local (localhost, 127.0.0.1, or ::1), got '${h}'." >&2
      exit 1
      ;;
  esac
  if [[ "$h" == "$PROD_HOST" || "$h" == *"$PROD_HOST"* ]]; then
    echo "ERROR: ${URL_KEY} must not point at the production host ${PROD_HOST}." >&2
    exit 1
  fi
  if [[ "$p" == "5433" || "$p" == "5434" ]]; then
    echo "ERROR: port ${p} looks like an isolated Docker mirror — use host Postgres (expected 5432)." >&2
    exit 1
  fi
}

# Target must be a local database before any production connection, dump, or backup.
assert_local_target "$PGHOST" "$PGPORT" "$PGDATABASE" "$TARGET_LABEL"

export PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE

REMOTE_VERIFY=$(cat <<'REMOTE_EOF'
set -euo pipefail
VOL='__PROD_VOL__'
PROD_DB='__PROD_DB__'
PROD_USER='__PROD_USER__'
mapfile -t CIDS < <(docker ps -q --filter "volume=${VOL}")
if ((${#CIDS[@]} != 1)); then
  echo "verify: expected exactly 1 running container on volume ${VOL}, got ${#CIDS[@]}" >&2
  exit 1
fi
CID="${CIDS[0]}"
if ! docker inspect "$CID" --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{println}}{{end}}{{end}}' \
  | grep -Fxq "$VOL"; then
  echo "verify: container ${CID} is not mounted on volume ${VOL}" >&2
  exit 1
fi
if ! docker exec "$CID" psql -U "$PROD_USER" -d "$PROD_DB" -tAc 'SELECT 1' >/dev/null 2>&1; then
  echo "verify: cannot connect to database ${PROD_DB} as ${PROD_USER} in ${CID}" >&2
  exit 1
fi
VER=$(docker exec "$CID" postgres --version | sed -n 's/.*PostgreSQL) \([0-9][0-9]*\).*/\1/p' | head -1)
if [[ -z "$VER" ]]; then
  echo "verify: could not parse PostgreSQL major version" >&2
  exit 1
fi
echo "PG_MAJOR=${VER}"
echo "PROD_CONTAINER=${CID}"
REMOTE_EOF
)

REMOTE_DUMP=$(cat <<'REMOTE_EOF'
set -euo pipefail
VOL='__PROD_VOL__'
PROD_DB='__PROD_DB__'
PROD_USER='__PROD_USER__'
mapfile -t CIDS < <(docker ps -q --filter "volume=${VOL}")
if ((${#CIDS[@]} != 1)); then
  echo "pg_dump: expected exactly 1 container on volume ${VOL}, got ${#CIDS[@]}" >&2
  exit 1
fi
CID="${CIDS[0]}"
if ! docker inspect "$CID" --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{println}}{{end}}{{end}}' \
  | grep -Fxq "$VOL"; then
  echo "pg_dump: container ${CID} is not mounted on volume ${VOL}" >&2
  exit 1
fi
if ! docker exec "$CID" psql -U "$PROD_USER" -d "$PROD_DB" -tAc 'SELECT 1' >/dev/null 2>&1; then
  echo "pg_dump: cannot connect to database ${PROD_DB} as ${PROD_USER} in ${CID}" >&2
  exit 1
fi
exec docker exec "$CID" pg_dump -U "$PROD_USER" -d "$PROD_DB" -Fc --no-owner --no-acl
REMOTE_EOF
)

subst_remote() {
  local tpl=$1
  tpl=${tpl//__PROD_VOL__/$PROD_VOL}
  tpl=${tpl//__PROD_DB__/$PROD_DB}
  tpl=${tpl//__PROD_USER__/$PROD_USER}
  printf '%s' "$tpl"
}

STAMP="$(date +%Y-%m-%d_%H%M%S)"
BACKUP_FILE="${BACKUP_DIR}/${PGDATABASE}_pre_sync_${STAMP}.dump"
PROD_DUMP=""
BACKUP_VERIFIED=0
SYNC_SUCCEEDED=0
umask 077

cleanup() {
  if [[ "${SYNC_SUCCEEDED}" -eq 1 ]]; then
    if [[ -n "${PROD_DUMP}" ]]; then
      rm -f "${PROD_DUMP}"
    fi
    return 0
  fi
  # If the target may already have been modified, keep the production dump
  # next to the pre-sync backup. Never delete backup files here.
  if [[ "${BACKUP_VERIFIED}" -eq 1 && -n "${PROD_DUMP}" && -s "${PROD_DUMP}" ]]; then
    local kept="${BACKUP_DIR}/${PGDATABASE}_prod_dump_${STAMP}.dump"
    mkdir -p "${BACKUP_DIR}"
    mv "${PROD_DUMP}" "${kept}"
    chmod 600 "${kept}" || true
    echo "Production dump kept at: ${kept}" >&2
    PROD_DUMP=""
    return 0
  fi
  if [[ -n "${PROD_DUMP}" ]]; then
    rm -f "${PROD_DUMP}"
  fi
}
trap cleanup EXIT INT TERM

discard_new_backup() {
  if [[ -n "${BACKUP_FILE}" && -e "${BACKUP_FILE}" ]]; then
    rm -f "${BACKUP_FILE}"
    echo "Removed invalid new backup file (existing backups were kept): ${BACKUP_FILE}" >&2
  fi
}

print_restore_instructions() {
  local prod_kept=$1
  echo "ERROR: local database '${PGDATABASE}' may be empty or only partly restored." >&2
  echo "Stop the backend, Celery worker, and Celery beat if they are running. Do not start them again until this database is restored from the pre-sync backup." >&2
  echo "Pre-sync backup: ${BACKUP_FILE}" >&2
  if [[ -n "${BACKUP_BYTES:-}" ]]; then
    echo "  backup bytes: ${BACKUP_BYTES}" >&2
    echo "  backup created: ${BACKUP_CREATED}" >&2
  fi
  if [[ -n "$prod_kept" ]]; then
    echo "Production dump kept: ${prod_kept}" >&2
  fi
  echo "Restore the previous local database (this replaces the public schema again):" >&2
  echo "  psql -h ${PGHOST} -p ${PGPORT} -U ${PGUSER} -d ${PGDATABASE} -v ON_ERROR_STOP=1 -c \"DROP SCHEMA public CASCADE; CREATE SCHEMA public;\"" >&2
  echo "  pg_restore -h ${PGHOST} -p ${PGPORT} -U ${PGUSER} -d ${PGDATABASE} --no-owner --role=${PGUSER} --exit-on-error ${BACKUP_FILE}" >&2
}

fail_restore() {
  local ec=$1
  local kept=""
  if [[ -n "${PROD_DUMP}" && -s "${PROD_DUMP}" ]]; then
    kept="${BACKUP_DIR}/${PGDATABASE}_prod_dump_${STAMP}.dump"
    mv "${PROD_DUMP}" "${kept}"
    chmod 600 "${kept}" || true
    PROD_DUMP=""
  fi
  echo "ERROR: restore of production into '${PGDATABASE}' failed (exit ${ec})." >&2
  print_restore_instructions "$kept"
  exit "$ec"
}

echo "== Local target (${URL_KEY} from ${LOCAL_ENV}) =="
echo "  host=${PGHOST} port=${PGPORT} database=${PGDATABASE} user=${PGUSER}"
echo "  backup directory: ${BACKUP_DIR}"

if ! psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc "SELECT 1" >/dev/null 2>&1; then
  echo "ERROR: cannot connect to local PostgreSQL (database 'postgres')" >&2
  exit 1
fi

LOCAL_MAJOR=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc "SHOW server_version;" | sed -n 's/^\([0-9][0-9]*\).*/\1/p')
echo "  local PostgreSQL major version: ${LOCAL_MAJOR}"

DB_EXISTS=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname = '${PGDATABASE}';" | tr -d '[:space:]')
if [[ "$DB_EXISTS" != "1" ]]; then
  echo "ERROR: local database '${PGDATABASE}' does not exist" >&2
  echo "This script resets an EXISTING database; it does not create one." >&2
  exit 1
fi

DB_OWNER=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
  "SELECT pg_catalog.pg_get_userbyid(datdba) FROM pg_database WHERE datname = '${PGDATABASE}';" | tr -d '[:space:]')
if [[ -z "$DB_OWNER" ]]; then
  echo "ERROR: could not read the owner of local database '${PGDATABASE}'. Local database was not modified." >&2
  exit 1
fi
if [[ ! "$PGUSER" =~ ^[A-Za-z_][A-Za-z0-9_]*$ || ! "$DB_OWNER" =~ ^[A-Za-z_][A-Za-z0-9_]*$ || ! "$PGDATABASE" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "ERROR: database role names must be simple identifiers. Local database was not modified." >&2
  exit 1
fi

# public is owned by pg_database_owner, so only the database owner can DROP SCHEMA.
# Backup and pg_restore stay on the application role so restored objects belong to it.
OWNER_USER="$PGUSER"
OWNER_PASSWORD="$PGPASSWORD"
if [[ "$DB_OWNER" != "$PGUSER" ]]; then
  MAINT_URL="${GADGETO_SYNC_MAINTENANCE_URL:-}"
  if [[ -z "$MAINT_URL" ]]; then
    MAINT_URL="$(read_env_value GADGETO_SYNC_MAINTENANCE_URL "$LOCAL_ENV")"
  fi
  if [[ -z "$MAINT_URL" ]]; then
    MAINT_URL="$(read_env_value TEST_DATABASE_URL "$LOCAL_ENV")"
  fi
  MAINT_JSON=""
  if [[ -n "$MAINT_URL" ]]; then
    if ! MAINT_JSON="$(parse_database_url "$MAINT_URL")"; then
      MAINT_JSON=""
    fi
  fi
  MAINT_USER=""
  MAINT_HOST=""
  MAINT_PORT=""
  if [[ -n "$MAINT_JSON" ]]; then
    MAINT_USER="$(json_field user <<< "$MAINT_JSON")"
    MAINT_HOST="$(json_field host <<< "$MAINT_JSON")"
    MAINT_PORT="$(json_field port <<< "$MAINT_JSON")"
    MAINT_PASSWORD="$(json_field password <<< "$MAINT_JSON")"
  fi
  local_owner_url=0
  case "$MAINT_HOST" in
    localhost|127.0.0.1|::1) local_owner_url=1 ;;
  esac
  if [[ "$local_owner_url" -ne 1 || "$MAINT_USER" != "$DB_OWNER" || "$MAINT_PORT" != "$PGPORT" || "$MAINT_HOST" == "$PROD_HOST" ]]; then
    echo "ERROR: role '${PGUSER}' does not own database '${PGDATABASE}' (owner: '${DB_OWNER}')." >&2
    echo "Only the database owner can drop schema public. No local password for '${DB_OWNER}' was found in GADGETO_SYNC_MAINTENANCE_URL or TEST_DATABASE_URL." >&2
    echo "Point one of those URLs at local role ${DB_OWNER}, or as a PostgreSQL superuser run:" >&2
    echo "  ALTER DATABASE ${PGDATABASE} OWNER TO ${PGUSER};" >&2
    echo "Local database was not modified." >&2
    exit 1
  fi
  OWNER_USER="$MAINT_USER"
  OWNER_PASSWORD="$MAINT_PASSWORD"
  echo "  database owner: ${DB_OWNER} (this role resets the schema; ${PGUSER} restores the data)"
  if ! PGPASSWORD="$OWNER_PASSWORD" psql -h "$PGHOST" -p "$PGPORT" -U "$OWNER_USER" -d "$PGDATABASE" -tAc "SELECT 1" >/dev/null 2>&1; then
    echo "ERROR: cannot connect to '${PGDATABASE}' as owner '${OWNER_USER}'. Local database was not modified." >&2
    exit 1
  fi
fi

psql_as_owner() {
  PGPASSWORD="$OWNER_PASSWORD" psql -h "$PGHOST" -p "$PGPORT" -U "$OWNER_USER" "$@"
}

echo "== Step 1: read-only production verification (SSH) =="
VERIFY_OUT=""
if ! VERIFY_OUT=$(ssh "${SSH_BATCH[@]}" "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_VERIFY")"); then
  echo "ERROR: production verification over SSH failed. Local database was not modified." >&2
  exit 1
fi
PROD_MAJOR=$(sed -n 's/^PG_MAJOR=//p' <<< "$VERIFY_OUT" | tail -1)
PROD_CID=$(sed -n 's/^PROD_CONTAINER=//p' <<< "$VERIFY_OUT" | tail -1)
if [[ -z "$PROD_MAJOR" || -z "$PROD_CID" ]]; then
  echo "ERROR: could not parse production verification output. Local database was not modified." >&2
  exit 1
fi
echo "  production container: ${PROD_CID} (volume ${PROD_VOL})"
echo "  production PostgreSQL major version: ${PROD_MAJOR}"

if [[ "$LOCAL_MAJOR" != "$PROD_MAJOR" ]]; then
  if [[ "${GADGETO_SYNC_ALLOW_PG_MISMATCH:-}" != "yes" ]]; then
    echo "ERROR: PostgreSQL major mismatch (local ${LOCAL_MAJOR} vs production ${PROD_MAJOR}). Local database was not modified." >&2
    echo "Set GADGETO_SYNC_ALLOW_PG_MISMATCH=yes to override (not recommended)." >&2
    exit 1
  fi
  echo "WARNING: continuing despite major version mismatch (override set)" >&2
fi

echo "== Step 2: backup directory and free space =="
mkdir -p "$BACKUP_DIR"
if [[ ! -w "$BACKUP_DIR" ]]; then
  echo "ERROR: backup directory is not writable: ${BACKUP_DIR}. Local database was not modified." >&2
  exit 1
fi
if [[ -e "$BACKUP_FILE" ]]; then
  echo "ERROR: backup path already exists: ${BACKUP_FILE}. Local database was not modified." >&2
  exit 1
fi

DB_BYTES=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT pg_database_size(current_database());" | tr -d '[:space:]')
if [[ ! "$DB_BYTES" =~ ^[0-9]+$ || "$DB_BYTES" -lt 1 ]]; then
  echo "ERROR: could not read size of local database '${PGDATABASE}'. Local database was not modified." >&2
  exit 1
fi
DB_KB=$(( (DB_BYTES + 1023) / 1024 ))
MARGIN_KB=262144
BACKUP_DEV=$(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $1}')
TMP_DEV=$(df -Pk "${TMPDIR:-/tmp}" | awk 'NR==2 {print $1}')
BACKUP_FREE_KB=$(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}')
TMP_FREE_KB=$(df -Pk "${TMPDIR:-/tmp}" | awk 'NR==2 {print $4}')
if [[ "$BACKUP_DEV" == "$TMP_DEV" ]]; then
  NEED_KB=$(( DB_KB + DB_KB + MARGIN_KB ))
  if [[ "$BACKUP_FREE_KB" -lt "$NEED_KB" ]]; then
    echo "ERROR: not enough free space on ${BACKUP_DEV} for the local backup and the production dump." >&2
    echo "  available_kb=${BACKUP_FREE_KB} required_kb=${NEED_KB} database_bytes=${DB_BYTES}" >&2
    echo "Local database was not modified." >&2
    exit 1
  fi
else
  if [[ "$BACKUP_FREE_KB" -lt $(( DB_KB + MARGIN_KB )) ]]; then
    echo "ERROR: not enough free space for the local backup in ${BACKUP_DIR}." >&2
    echo "  available_kb=${BACKUP_FREE_KB} required_kb=$(( DB_KB + MARGIN_KB )) database_bytes=${DB_BYTES}" >&2
    echo "Local database was not modified." >&2
    exit 1
  fi
  if [[ "$TMP_FREE_KB" -lt $(( DB_KB + MARGIN_KB )) ]]; then
    echo "ERROR: not enough free space in ${TMPDIR:-/tmp} for the production dump." >&2
    echo "  available_kb=${TMP_FREE_KB} required_kb=$(( DB_KB + MARGIN_KB )) database_bytes=${DB_BYTES}" >&2
    echo "Local database was not modified." >&2
    exit 1
  fi
fi
echo "  database size: ${DB_BYTES} bytes"
echo "  free space check: ok"

echo "== Step 3: stream production dump to a local temp file =="
PROD_DUMP="$(mktemp -t gadgeto-prod-sync.XXXXXX.dump)"
chmod 600 "$PROD_DUMP"
set +e
ssh "${SSH_BATCH[@]}" "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_DUMP")" >"$PROD_DUMP"
DUMP_EC=${PIPESTATUS[0]}
set -e
if [[ "$DUMP_EC" -ne 0 ]]; then
  echo "ERROR: remote pg_dump or SSH failed (exit ${DUMP_EC}). Local database was not modified." >&2
  exit "$DUMP_EC"
fi
if [[ ! -s "$PROD_DUMP" ]]; then
  echo "ERROR: production dump file is empty. Local database was not modified." >&2
  exit 1
fi

echo "== Step 4: validate production dump (pg_restore --list) =="
set +e
pg_restore --list "$PROD_DUMP" >/dev/null
LIST_EC=$?
set -e
if [[ "$LIST_EC" -ne 0 ]]; then
  echo "ERROR: production dump validation failed (pg_restore --list exit ${LIST_EC}). Local database was not modified." >&2
  exit "$LIST_EC"
fi

echo "== Step 5: full backup of local ${PGDATABASE} (before any schema change) =="
set +e
pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
  -Fc --no-owner --no-acl -f "$BACKUP_FILE"
LOCAL_DUMP_EC=$?
set -e
if [[ "$LOCAL_DUMP_EC" -ne 0 ]]; then
  discard_new_backup
  echo "ERROR: local backup failed (pg_dump exit ${LOCAL_DUMP_EC}). Local database was not modified." >&2
  exit "$LOCAL_DUMP_EC"
fi
if [[ ! -s "$BACKUP_FILE" ]]; then
  discard_new_backup
  echo "ERROR: local backup file is missing or empty. Local database was not modified." >&2
  exit 1
fi
chmod 600 "$BACKUP_FILE"

echo "== Step 6: validate local backup (pg_restore --list) =="
set +e
pg_restore --list "$BACKUP_FILE" >/dev/null
BACKUP_LIST_EC=$?
set -e
if [[ "$BACKUP_LIST_EC" -ne 0 ]]; then
  discard_new_backup
  echo "ERROR: local backup validation failed (pg_restore --list exit ${BACKUP_LIST_EC}). Local database was not modified." >&2
  exit "$BACKUP_LIST_EC"
fi

BACKUP_BYTES="$(stat -c %s "$BACKUP_FILE")"
BACKUP_CREATED="$(date -r "$BACKUP_FILE" +%Y-%m-%dT%H:%M:%S%z)"
if [[ -z "$BACKUP_BYTES" || "$BACKUP_BYTES" -lt 1 ]]; then
  discard_new_backup
  echo "ERROR: could not read local backup size. Local database was not modified." >&2
  exit 1
fi
BACKUP_VERIFIED=1
echo "  backup file: ${BACKUP_FILE}"
echo "  backup bytes: ${BACKUP_BYTES}"
echo "  backup created: ${BACKUP_CREATED}"

if [[ "$BACKUP_VERIFIED" -ne 1 || ! -s "$BACKUP_FILE" ]]; then
  echo "ERROR: refusing to modify ${PGDATABASE} without a verified backup." >&2
  exit 1
fi

echo "== Step 7: reset public schema in ${PGDATABASE} as ${OWNER_USER} (drop + create schema) =="
psql_as_owner -d "$PGDATABASE" -v ON_ERROR_STOP=1 -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${PGDATABASE}' AND pid <> pg_backend_pid();"
psql_as_owner -d "$PGDATABASE" -v ON_ERROR_STOP=1 -c \
  "DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO \"${PGUSER}\"; GRANT CREATE ON DATABASE \"${PGDATABASE}\" TO \"${PGUSER}\";"

echo "== Step 8: pg_restore production dump into ${PGDATABASE} =="
set +e
pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
  --no-owner --role="$PGUSER" --exit-on-error "$PROD_DUMP"
RESTORE_EC=$?
set -e
if [[ "$RESTORE_EC" -ne 0 ]]; then
  fail_restore "$RESTORE_EC"
fi

echo "== Step 9: post-restore checks =="
PSQL_ONE=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT 1" | tr -d '[:space:]')
if [[ "$PSQL_ONE" != "1" ]]; then
  echo "ERROR: connectivity check failed (SELECT 1 -> ${PSQL_ONE:-empty})." >&2
  fail_restore 1
fi
REV=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT version_num FROM alembic_version;" | tr -d '[:space:]')
if [[ -z "$REV" ]]; then
  echo "ERROR: alembic_version missing or empty after restore." >&2
  fail_restore 1
fi
PRODUCTS=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT count(*) FROM products;" | tr -d '[:space:]')
if [[ ! "$PRODUCTS" =~ ^[0-9]+$ ]]; then
  echo "ERROR: could not count products after restore." >&2
  fail_restore 1
fi
TABLES=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE';" | tr -d '[:space:]')
if [[ ! "$TABLES" =~ ^[0-9]+$ || "$TABLES" -lt 1 ]]; then
  echo "ERROR: could not count public tables after restore." >&2
  fail_restore 1
fi

SYNC_SUCCEEDED=1

echo ""
echo "OK: local database '${PGDATABASE}' synchronized from production."
echo "  source:                ${URL_KEY}"
echo "  backup:                ${BACKUP_FILE}"
echo "  backup bytes:          ${BACKUP_BYTES}"
echo "  backup created:        ${BACKUP_CREATED}"
echo "  ssh/pg_dump exit code: ${DUMP_EC}"
echo "  pg_restore exit code:  ${RESTORE_EC}"
echo "  products:              ${PRODUCTS}"
echo "  public tables:         ${TABLES}"
echo "  Alembic revision:      ${REV}"
echo "  connect (no password): postgresql://${PGUSER}@${PGHOST}:${PGPORT}/${PGDATABASE}"
echo "Restore this backup later with:"
echo "  psql -h ${PGHOST} -p ${PGPORT} -U ${PGUSER} -d ${PGDATABASE} -v ON_ERROR_STOP=1 -c \"DROP SCHEMA public CASCADE; CREATE SCHEMA public;\""
echo "  pg_restore -h ${PGHOST} -p ${PGPORT} -U ${PGUSER} -d ${PGDATABASE} --no-owner --role=${PGUSER} --exit-on-error ${BACKUP_FILE}"
