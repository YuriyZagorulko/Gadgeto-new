#!/usr/bin/env bash
# Clone Gadgeto production PostgreSQL into an isolated local Docker mirror.
# Read-only on production (pg_dump via docker exec). Does not touch local gadgeto/gadgeto_test.
#
# Prerequisites:
#   export GADGETO_PROD_SSH='you@146.158.30.138'
#   ~/.config/gadgeto/prod-mirror.env (mode 600) with POSTGRES_USER, POSTGRES_DB, POSTGRES_PASSWORD
#
# Usage: ./scripts/clone_prod_postgres_to_local_mirror.sh

set -euo pipefail

: "${GADGETO_PROD_SSH:?Export GADGETO_PROD_SSH=you@146.158.30.138 first}"

ENV_FILE="${GADGETO_PROD_MIRROR_ENV:-$HOME/.config/gadgeto/prod-mirror.env}"
CN=gadgeto-prod-mirror
VOL=gadgeto_prod_mirror_pgdata
PORT=5434
PROD_VOL=a9c6lsvaa2yg7okpn865mrrh_postgres-data
PROD_DB=gadgeto
PROD_USER=gadgeto
EXPECTED_ALEMBIC_REV="${GADGETO_EXPECTED_ALEMBIC_REV:-062_orders_backfill_run_type}"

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

fail_partial() {
  echo "ERROR: $1" >&2
  if docker ps -a --format '{{.Names}}' | grep -qx "$CN"; then
    echo "NOTE: local container '$CN' may exist with partial data (volume '$VOL')." >&2
    echo "Inspect: docker ps -a --filter name=^${CN}$ ; docker volume ls --filter name=^${VOL}$" >&2
    echo "Remove only after confirming names: docker rm -f ${CN} && docker volume rm ${VOL}" >&2
  fi
  exit 1
}

if [[ ! -r "$ENV_FILE" ]]; then
  echo "ERROR: missing env file: $ENV_FILE (create with POSTGRES_USER/DB/PASSWORD, chmod 600)" >&2
  exit 1
fi
# shellcheck disable=SC1090
set -a
source "$ENV_FILE"
set +a
: "${POSTGRES_USER:?POSTGRES_USER missing in env file}"
: "${POSTGRES_DB:?POSTGRES_DB missing in env file}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD missing in env file}"

if docker ps -a --format '{{.Names}}' | grep -qx "$CN"; then
  echo "ERROR: container $CN already exists. Choose another target or remove manually after verifying the name." >&2
  exit 1
fi
if docker volume inspect "$VOL" >/dev/null 2>&1; then
  echo "ERROR: volume $VOL already exists. This script never deletes volumes automatically." >&2
  exit 1
fi

echo "== Step 1: read-only production verification (SSH) =="
VERIFY_OUT=""
if ! VERIFY_OUT=$(ssh -o BatchMode=yes "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_VERIFY")"); then
  fail_partial "production verification over SSH failed"
fi
PG_MAJOR=$(sed -n 's/^PG_MAJOR=//p' <<< "$VERIFY_OUT" | tail -1)
PROD_CID=$(sed -n 's/^PROD_CONTAINER=//p' <<< "$VERIFY_OUT" | tail -1)
if [[ -z "$PG_MAJOR" || -z "$PROD_CID" ]]; then
  fail_partial "could not parse production verification output"
fi
PG_IMAGE="${GADGETO_PROD_PG_IMAGE:-postgres:${PG_MAJOR}-alpine}"
echo "Production container: ${PROD_CID} (volume ${PROD_VOL}, database ${PROD_DB})"
echo "Production PostgreSQL major version: ${PG_MAJOR}"
echo "Local image: ${PG_IMAGE}"

echo "== Step 2: create isolated local mirror =="
docker volume create "$VOL" >/dev/null
if ! docker run -d --name "$CN" -p "${PORT}:5432" -v "${VOL}:/var/lib/postgresql/data" \
  --env-file "$ENV_FILE" "$PG_IMAGE" >/dev/null; then
  fail_partial "docker run failed for local mirror"
fi

for i in $(seq 1 60); do
  if docker exec "$CN" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q 2>/dev/null; then
    break
  fi
  if [[ "$i" -eq 60 ]]; then
    fail_partial "local Postgres did not become ready"
  fi
  sleep 2
done

echo "== Step 3: stream pg_dump | pg_restore =="
set +e
ssh -o BatchMode=yes "$GADGETO_PROD_SSH" "bash -s" <<< "$(subst_remote "$REMOTE_DUMP")" \
  | docker exec -i "$CN" pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      --no-owner --role="$POSTGRES_USER" --exit-on-error
DUMP_EC=${PIPESTATUS[0]}
RESTORE_EC=${PIPESTATUS[1]}
set -e

if [[ "$DUMP_EC" -ne 0 ]]; then
  fail_partial "remote pg_dump or SSH failed (exit ${DUMP_EC})"
fi
if [[ "$RESTORE_EC" -ne 0 ]]; then
  fail_partial "local pg_restore failed (exit ${RESTORE_EC})"
fi

echo "== Step 4: post-restore checks =="
docker exec "$CN" pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q
PSQL_ONE=$(docker exec "$CN" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc 'SELECT 1' | tr -d '[:space:]')
if [[ "$PSQL_ONE" != "1" ]]; then
  fail_partial "local connectivity check failed (SELECT 1 -> ${PSQL_ONE:-empty})"
fi

LOCAL_PG_VER=$(docker exec "$CN" postgres --version 2>/dev/null || true)
REV=$(docker exec "$CN" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc 'SELECT version_num FROM alembic_version;' | tr -d '[:space:]')
if [[ -z "$REV" ]]; then
  fail_partial "alembic_version is missing or empty after restore"
fi

echo ""
echo "OK: clone completed successfully"
echo "  ssh/pg_dump exit code: ${DUMP_EC}"
echo "  pg_restore exit code:  ${RESTORE_EC}"
echo "  local PostgreSQL:      ${LOCAL_PG_VER}"
echo "  Alembic revision:      ${REV}"
if [[ "$REV" != "$EXPECTED_ALEMBIC_REV" ]]; then
  echo "  NOTE: revision differs from expected '${EXPECTED_ALEMBIC_REV}' (showing actual value above)" >&2
fi
echo "  connect (no password): postgresql://${POSTGRES_USER}@127.0.0.1:${PORT}/${POSTGRES_DB}"
echo "  credentials file:      ${ENV_FILE}"
