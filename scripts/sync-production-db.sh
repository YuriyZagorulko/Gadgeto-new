#!/usr/bin/env bash
# Replace local development database `gadgeto` with a fresh copy from production.
# Production: read-only pg_dump streamed to a local temp file (never stored on server).
#
# Setup (once): set GADGETO_PROD_SSH in the repo root .env (see .env.example).
#
# Run:
#   GADGETO_SYNC_CONFIRM=yes ./scripts/sync-production-db.sh
#   # or:  ./scripts/sync-production-db.sh --yes
#
# Uses DATABASE_URL from the repo root .env (same as local backend/docker dev).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL_ENV="${GADGETO_LOCAL_ENV:-$ROOT/.env}"

PROD_HOST=146.158.30.138
PROD_VOL=a9c6lsvaa2yg7okpn865mrrh_postgres-data
PROD_DB=gadgeto
PROD_USER=gadgeto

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
if [[ $# -gt 0 ]]; then
  for arg in "$@"; do
    case "$arg" in
      --yes) YES=1 ;;
      -h|--help)
        sed -n '1,22p' "$0"
        exit 0
        ;;
      *)
        echo "Unknown argument: $arg (use --yes or --help)" >&2
        exit 2
        ;;
    esac
  done
fi
if [[ "${GADGETO_SYNC_CONFIRM:-}" == "yes" ]]; then
  YES=1
fi
if [[ "$YES" -ne 1 ]]; then
  echo "Refusing to run without confirmation." >&2
  echo "This will DROP and recreate the local database 'gadgeto' and replace all data." >&2
  echo "Run:  GADGETO_SYNC_CONFIRM=yes $0" >&2
  echo "  or:  $0 --yes" >&2
  exit 2
fi

if [[ ! -f "$LOCAL_ENV" ]]; then
  echo "ERROR: missing $LOCAL_ENV — create it from .env.example with DATABASE_URL for local dev." >&2
  exit 1
fi

if [[ -z "${GADGETO_PROD_SSH:-}" ]]; then
  GADGETO_PROD_SSH="$(read_env_value GADGETO_PROD_SSH "$LOCAL_ENV")"
fi
validate_prod_ssh "$GADGETO_PROD_SSH"

DATABASE_URL="$(read_env_value DATABASE_URL "$LOCAL_ENV")"
if [[ -z "$DATABASE_URL" ]]; then
  echo "ERROR: DATABASE_URL not set in $LOCAL_ENV" >&2
  exit 1
fi

DB_JSON="$(
  DATABASE_URL="$DATABASE_URL" python3 <<'PY'
import json, os, sys
from urllib.parse import urlparse, unquote

raw = os.environ["DATABASE_URL"].strip()
if raw.startswith("postgresql+asyncpg://"):
    raw = "postgresql://" + raw[len("postgresql+asyncpg://") :]
elif raw.startswith("postgresql://"):
    pass
else:
    sys.stderr.write("ERROR: DATABASE_URL must use postgresql:// or postgresql+asyncpg://\n")
    sys.exit(1)

parsed = urlparse(raw)
if not parsed.hostname or not parsed.path:
    sys.stderr.write("ERROR: invalid DATABASE_URL\n")
    sys.exit(1)

db = unquote(parsed.path.lstrip("/").split("?")[0] or "")
user = unquote(parsed.username or "")
password = unquote(parsed.password or "")
host = parsed.hostname
port = parsed.port if parsed.port is not None else 5432

print(json.dumps({"host": host, "port": port, "user": user, "password": password, "database": db}))
PY
)" || exit 1

PGHOST="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["host"])' <<< "$DB_JSON")"
PGPORT="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["port"])' <<< "$DB_JSON")"
PGUSER="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["user"])' <<< "$DB_JSON")"
PGPASSWORD="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["password"])' <<< "$DB_JSON")"
PGDATABASE="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["database"])' <<< "$DB_JSON")"

assert_local_target() {
  local h=$1 p=$2 d=$3
  if [[ "$d" != "gadgeto" ]]; then
    echo "ERROR: DATABASE_URL must target database 'gadgeto', got '$d'" >&2
    exit 1
  fi
  case "$h" in
    localhost|127.0.0.1|::1) ;;
    *)
      echo "ERROR: DATABASE_URL host must be local (localhost/127.0.0.1), got '$h'" >&2
      exit 1
      ;;
  esac
  if [[ "$h" == "$PROD_HOST" || "$h" == *"$PROD_HOST"* ]]; then
    echo "ERROR: DATABASE_URL must not point at production host" >&2
    exit 1
  fi
  if [[ "$p" == "5433" || "$p" == "5434" ]]; then
    echo "ERROR: port $p looks like an isolated Docker mirror — use host Postgres for gadgeto (expected 5432)" >&2
    exit 1
  fi
}

assert_local_target "$PGHOST" "$PGPORT" "$PGDATABASE"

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

export PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE

TMPFILE="$(mktemp -t gadgeto-prod-sync.XXXXXX.dump)"
cleanup() {
  rm -f "$TMPFILE"
}
trap cleanup EXIT INT TERM

echo "== Local target (from $LOCAL_ENV) =="
echo "  host=${PGHOST} port=${PGPORT} database=${PGDATABASE} user=${PGUSER}"
if ! psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc "SELECT 1" >/dev/null 2>&1; then
  echo "ERROR: cannot connect to local PostgreSQL (database 'postgres')" >&2
  exit 1
fi

LOCAL_MAJOR=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc "SHOW server_version;" | sed -n 's/^\([0-9][0-9]*\).*/\1/p')
echo "  local PostgreSQL major version: ${LOCAL_MAJOR}"

echo "== Step 1: read-only production verification (SSH) =="
VERIFY_OUT=""
if ! VERIFY_OUT=$(ssh -o BatchMode=yes "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_VERIFY")"); then
  echo "ERROR: production verification over SSH failed" >&2
  exit 1
fi
PROD_MAJOR=$(sed -n 's/^PG_MAJOR=//p' <<< "$VERIFY_OUT" | tail -1)
PROD_CID=$(sed -n 's/^PROD_CONTAINER=//p' <<< "$VERIFY_OUT" | tail -1)
if [[ -z "$PROD_MAJOR" || -z "$PROD_CID" ]]; then
  echo "ERROR: could not parse production verification output" >&2
  exit 1
fi
echo "  production container: ${PROD_CID} (volume ${PROD_VOL})"
echo "  production PostgreSQL major version: ${PROD_MAJOR}"

if [[ "$LOCAL_MAJOR" != "$PROD_MAJOR" ]]; then
  if [[ "${GADGETO_SYNC_ALLOW_PG_MISMATCH:-}" != "yes" ]]; then
    echo "ERROR: PostgreSQL major mismatch (local ${LOCAL_MAJOR} vs production ${PROD_MAJOR})" >&2
    echo "Set GADGETO_SYNC_ALLOW_PG_MISMATCH=yes to override (not recommended)." >&2
    exit 1
  fi
  echo "WARNING: continuing despite major version mismatch (override set)" >&2
fi

echo "== Step 2: stream production dump to local temp file =="
set +e
ssh -o BatchMode=yes "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_DUMP")" >"$TMPFILE"
DUMP_EC=${PIPESTATUS[0]}
set -e

if [[ "$DUMP_EC" -ne 0 ]]; then
  echo "ERROR: remote pg_dump or SSH failed (exit ${DUMP_EC}); local database not modified" >&2
  exit "$DUMP_EC"
fi
if [[ ! -s "$TMPFILE" ]]; then
  echo "ERROR: dump file is empty; local database not modified" >&2
  exit 1
fi

echo "== Step 3: validate dump (pg_restore --list) =="
set +e
pg_restore --list "$TMPFILE" >/dev/null
LIST_EC=${PIPESTATUS[0]}
set -e
if [[ "$LIST_EC" -ne 0 ]]; then
  echo "ERROR: dump validation failed (pg_restore --list exit ${LIST_EC}); local database not modified" >&2
  exit "$LIST_EC"
fi

echo "== Step 4: check local privileges before replacing ${PGDATABASE} =="
PRIV=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
  "SELECT (rolsuper OR rolcreatedb) FROM pg_roles WHERE rolname = '$PGUSER';" | tr -d '[:space:]')
if [[ "$PRIV" != "t" ]]; then
  echo "ERROR: local role '$PGUSER' lacks SUPERUSER or CREATEDB (required to drop/create database)" >&2
  exit 1
fi

DB_EXISTS=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname = '$PGDATABASE';" | tr -d '[:space:]')
if [[ "$DB_EXISTS" == "1" ]]; then
  CAN_DROP=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
    "SELECT pg_catalog.pg_get_userbyid(d.datdba) = '$PGUSER' OR (SELECT rolsuper FROM pg_roles WHERE rolname = '$PGUSER') \
     FROM pg_database d WHERE d.datname = '$PGDATABASE';" | tr -d '[:space:]')
  if [[ "$CAN_DROP" != "t" ]]; then
    echo "ERROR: '$PGUSER' is not owner of database '$PGDATABASE' and cannot drop it" >&2
    exit 1
  fi
fi

ROLE_EXISTS=$(psql -h "$PGHOST" -p "$PGPORT" -d postgres -tAc \
  "SELECT 1 FROM pg_roles WHERE rolname = '$PGUSER';" | tr -d '[:space:]')
if [[ "$ROLE_EXISTS" != "1" ]]; then
  echo "ERROR: local role '$PGUSER' does not exist (cannot set OWNER on CREATE DATABASE)" >&2
  exit 1
fi

echo "== Step 5: replace local database ${PGDATABASE} (drop + create) =="
psql -h "$PGHOST" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$PGDATABASE' AND pid <> pg_backend_pid();"
psql -h "$PGHOST" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c \
  "DROP DATABASE IF EXISTS \"$PGDATABASE\" WITH (FORCE);"
psql -h "$PGHOST" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c \
  "CREATE DATABASE \"$PGDATABASE\" OWNER \"$PGUSER\";"

echo "== Step 6: pg_restore into ${PGDATABASE} =="
set +e
pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
  --no-owner --role="$PGUSER" --exit-on-error "$TMPFILE"
RESTORE_EC=$?
set -e

if [[ "$RESTORE_EC" -ne 0 ]]; then
  echo "ERROR: pg_restore failed (exit ${RESTORE_EC}); database may be empty or partial" >&2
  exit "$RESTORE_EC"
fi

echo "== Step 7: post-restore checks =="
PSQL_ONE=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT 1" | tr -d '[:space:]')
if [[ "$PSQL_ONE" != "1" ]]; then
  echo "ERROR: connectivity check failed (SELECT 1 -> ${PSQL_ONE:-empty})" >&2
  exit 1
fi
REV=$(psql -h "$PGHOST" -p "$PGPORT" -d "$PGDATABASE" -tAc "SELECT version_num FROM alembic_version;" | tr -d '[:space:]')
if [[ -z "$REV" ]]; then
  echo "ERROR: alembic_version missing or empty after restore" >&2
  exit 1
fi

echo ""
echo "OK: local database '${PGDATABASE}' synchronized from production."
echo "  ssh/pg_dump exit code: ${DUMP_EC}"
echo "  pg_restore --list:     ok"
echo "  pg_restore exit code:  ${RESTORE_EC}"
echo "  Alembic revision:      ${REV}"
echo "  connect (no password): postgresql://${PGUSER}@${PGHOST}:${PGPORT}/${PGDATABASE}"
