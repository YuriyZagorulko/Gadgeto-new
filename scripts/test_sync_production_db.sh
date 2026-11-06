#!/usr/bin/env bash
# Hermetic checks for scripts/sync-production-db.sh.
# Postgres, SSH, and production are stubbed. No real database is contacted.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/scripts/sync-production-db.sh"
WORK="$(mktemp -d)"
BIN="$WORK/bin"
FAILURES=0

cleanup_work() { rm -rf "$WORK"; }
trap cleanup_work EXIT

mkdir -p "$BIN"

cat >"$BIN/psql" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
log="${GADGETO_TEST_LOG:?}"
db=""
sql=""
user=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|-p) shift 2 ;;
    -U) user=$2; shift 2 ;;
    -d) db=$2; shift 2 ;;
    -c|-tAc) sql=$2; shift 2 ;;
    -v) shift ;;
    *) shift ;;
  esac
done
sql_compact=$(printf '%s' "$sql" | tr -s '[:space:]' ' ')
printf 'PSQL user=%s db=%s sql=%s\n' "$user" "$db" "$sql_compact" >>"$log"
if [[ "$sql_compact" == *pg_database_size* ]]; then echo 1000; exit 0; fi
if [[ "$sql_compact" == *pg_get_userbyid* ]]; then
  owner="${GADGETO_TEST_DB_OWNER:-}"
  if [[ -z "$owner" ]]; then owner="${PGUSER:-}"; fi
  printf '%s\n' "$owner"
  exit 0
fi
if [[ "$sql_compact" == *pg_terminate_backend* ]]; then echo t; exit 0; fi
if [[ "$sql_compact" == *DROP\ SCHEMA* ]]; then
  printf 'DESTRUCTIVE db=%s user=%s\n' "$db" "$user" >>"$log"
  exit 0
fi
if [[ "$sql_compact" == GRANT\ * ]]; then exit 0; fi
if [[ "$sql_compact" == *alembic_version* ]]; then echo "098_supplier_purchase_cost_usd"; exit 0; fi
if [[ "$sql_compact" == *FROM\ products* ]]; then echo 90368; exit 0; fi
if [[ "$sql_compact" == *information_schema.tables* ]]; then echo 73; exit 0; fi
if [[ "$sql_compact" == *server_version* ]]; then echo "16.15"; exit 0; fi
if [[ "$sql_compact" == *pg_database* ]]; then echo 1; exit 0; fi
if [[ "$sql_compact" == *SELECT\ 1* ]]; then echo 1; exit 0; fi
printf 'UNHANDLED sql=%s\n' "$sql_compact" >>"$log"
exit 1
EOF

cat >"$BIN/pg_dump" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
log="${GADGETO_TEST_LOG:?}"
db=""
outfile=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|-p|-U|-d|-f)
      if [[ "$1" == -d ]]; then db=$2; fi
      if [[ "$1" == -f ]]; then outfile=$2; fi
      shift 2
      ;;
    *) shift ;;
  esac
done
printf 'BACKUP db=%s file=%s\n' "$db" "$outfile" >>"$log"
rc="${GADGETO_TEST_DUMP_RC:-0}"
if [[ "$rc" != 0 ]]; then exit "$rc"; fi
if [[ -z "$outfile" ]]; then echo "pg_dump stub: missing -f" >&2; exit 1; fi
content="${GADGETO_TEST_DUMP_CONTENT:-VALID DUMP}"
if [[ "$content" == "EMPTY" ]]; then
  : >"$outfile"
else
  printf '%s\n' "$content" >"$outfile"
fi
exit 0
EOF

cat >"$BIN/pg_restore" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
log="${GADGETO_TEST_LOG:?}"
mode=restore
db=""
file=""
user=""
args=("$@")
i=0
while [[ $i -lt ${#args[@]} ]]; do
  a=${args[$i]}
  case "$a" in
    --list) mode=list ;;
    -d) i=$((i + 1)); db=${args[$i]} ;;
    -U) i=$((i + 1)); user=${args[$i]} ;;
    -h|-p) i=$((i + 1)) ;;
    *)
      if [[ "$a" != -* ]]; then file=$a; fi
      ;;
  esac
  i=$((i + 1))
done
printf 'PGRESTORE mode=%s db=%s user=%s file=%s\n' "$mode" "$db" "$user" "$file" >>"$log"
if [[ "$mode" == list ]]; then
  [[ -s "$file" ]] || exit 1
  content=$(cat "$file")
  [[ "$content" == *CORRUPT* ]] && exit 1
  [[ "$content" == *VALID\ DUMP* ]] && exit 0
  exit 1
fi
exit "${GADGETO_TEST_RESTORE_RC:-0}"
EOF

cat >"$BIN/ssh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cat >/dev/null
count_file="${GADGETO_TEST_SSH_COUNT:?}"
n=$(cat "$count_file")
n=$((n + 1))
printf '%s\n' "$n" >"$count_file"
if [[ "$n" -eq 1 ]]; then
  printf 'PG_MAJOR=16\nPROD_CONTAINER=abc123\n'
  exit 0
fi
printf 'VALID DUMP\n'
exit 0
EOF

chmod 755 "$BIN/psql" "$BIN/pg_dump" "$BIN/pg_restore" "$BIN/ssh"

assert_order() {
  local log=$1
  python3 - "$log" <<'PY'
import sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
backup = next(i for i, line in enumerate(lines) if line.startswith("BACKUP "))
lists = [i for i, line in enumerate(lines) if "mode=list" in line and i > backup]
if not lists:
    raise SystemExit("backup was not passed to pg_restore --list")
restore_list = lists[0]
destructive = [i for i, line in enumerate(lines) if line.startswith("DESTRUCTIVE ") or "pg_terminate_backend" in line or "DROP SCHEMA" in line]
if not destructive:
    raise SystemExit("expected a destructive statement after the backup")
if min(destructive) <= restore_list:
    raise SystemExit(f"destructive work at {min(destructive)} is not after backup list {restore_list}")
PY
}

no_destructive() {
  local log=$1
  if [[ -f "$log" ]] && grep -E 'DESTRUCTIVE |DROP SCHEMA|pg_terminate_backend' "$log" >/dev/null; then
    echo "destructive SQL was issued" >&2
    return 1
  fi
}

run_sync() {
  local envfile=$1
  local backup_dir=$2
  local log=$3
  shift 3
  local ssh_count
  ssh_count="$(dirname "$log")/ssh_count"
  printf '0\n' >"$ssh_count"
  : >"$log"
  (
    unset GADGETO_PROD_SSH GADGETO_SYNC_CONFIRM GADGETO_SYNC_SSH_INTERACTIVE GADGETO_SYNC_ALLOW_PG_MISMATCH
    export PATH="$BIN:$PATH"
    export GADGETO_LOCAL_ENV="$envfile"
    export GADGETO_BACKUP_DIR="$backup_dir"
    export GADGETO_TEST_LOG="$log"
    export GADGETO_TEST_SSH_COUNT="$ssh_count"
    export GADGETO_TEST_DUMP_RC="${GADGETO_TEST_DUMP_RC:-0}"
    export GADGETO_TEST_DUMP_CONTENT="${GADGETO_TEST_DUMP_CONTENT:-VALID DUMP}"
    export GADGETO_TEST_RESTORE_RC="${GADGETO_TEST_RESTORE_RC:-0}"
    export GADGETO_TEST_DB_OWNER="${GADGETO_TEST_DB_OWNER:-}"
    hash -r
    bash "$SCRIPT" "$@"
  )
}

write_env() {
  local file=$1
  local database_url=$2
  local test_url=$3
  cat >"$file" <<EOF
DATABASE_URL=${database_url}
TEST_DATABASE_URL=${test_url}
GADGETO_PROD_SSH=yuri@192.168.1.107
EOF
}

glob_count() {
  python3 -c 'import glob, sys; print(len(glob.glob(sys.argv[1])))' "$1"
}

pass() { printf 'PASS %s\n' "$1"; }
fail() { printf 'FAIL %s\n' "$1" >&2; FAILURES=$((FAILURES + 1)); }

GOOD_DB="postgresql+asyncpg://gadgeto:gadgeto@localhost:5432/gadgeto"
POISON_TEST="postgresql+asyncpg://gadgeto_test:gadgeto_test@192.168.1.107:5432/gadgeto_test"
GOOD_TEST="postgresql+asyncpg://gadgeto_test:gadgeto_test@127.0.0.1:5432/gadgeto_test"
POISON_DB="postgresql+asyncpg://gadgeto:gadgeto@192.168.1.107:5432/gadgeto"

# 1. Default target is DATABASE_URL / gadgeto even if TEST_DATABASE_URL is illegal.
case_default_database_url() {
  local dir="$WORK/default"
  mkdir -p "$dir/backups"
  printf 'KEEPME\n' >"$dir/backups/old_manual.dump"
  write_env "$dir/env" "$GOOD_DB" "$POISON_TEST"
  local out
  out=$(run_sync "$dir/env" "$dir/backups" "$dir/log" --yes)
  assert_order "$dir/log"
  grep -E '^DESTRUCTIVE db=gadgeto user=gadgeto$' "$dir/log" >/dev/null
  if grep -E '^DESTRUCTIVE db=gadgeto_test ' "$dir/log" >/dev/null; then
    echo "default run touched gadgeto_test" >&2
    return 1
  fi
  grep -F "source:                DATABASE_URL" <<<"$out" >/dev/null
  grep -F "database 'gadgeto'" <<<"$out" >/dev/null
  grep -F "products:              90368" <<<"$out" >/dev/null
  grep -F "public tables:         73" <<<"$out" >/dev/null
  grep -F "Alembic revision:      098_supplier_purchase_cost_usd" <<<"$out" >/dev/null
  [[ "$(glob_count "$dir/backups/gadgeto_pre_sync_*.dump")" -eq 1 ]]
  grep -F 'VALID DUMP' "$dir/backups"/gadgeto_pre_sync_*.dump >/dev/null
  [[ "$(glob_count "$dir/backups/gadgeto_prod_dump_*.dump")" -eq 0 ]]
  grep -F 'KEEPME' "$dir/backups/old_manual.dump" >/dev/null
  grep -F -- '-Fc' "$SCRIPT" >/dev/null
  if grep -F -- '--exclude-table' "$SCRIPT" >/dev/null; then
    echo "dump excludes tables" >&2
    return 1
  fi
}

# 2/6. Wrong host, wrong database name, mirror port.
case_rejects_bad_target() {
  local dir="$WORK/bad"
  mkdir -p "$dir"
  write_env "$dir/host.env" "postgresql://gadgeto:gadgeto@10.1.2.3:5432/gadgeto" "$GOOD_TEST"
  if run_sync "$dir/host.env" "$dir/backups-host" "$dir/host.log" --yes >"$dir/host.out" 2>"$dir/host.err"; then
    echo "remote host was accepted" >&2
    return 1
  fi
  no_destructive "$dir/host.log"
  [[ "$(glob_count "$dir/backups-host/gadgeto_pre_sync_*.dump")" -eq 0 ]]

  write_env "$dir/name.env" "postgresql://gadgeto:gadgeto@localhost:5432/gadgeto_test" "$GOOD_TEST"
  if run_sync "$dir/name.env" "$dir/backups-name" "$dir/name.log" --yes >"$dir/name.out" 2>"$dir/name.err"; then
    echo "non-gadgeto database was accepted by default" >&2
    return 1
  fi
  no_destructive "$dir/name.log"
  grep -F "must target database 'gadgeto'" "$dir/name.err" >/dev/null

  write_env "$dir/prod.env" "$POISON_DB" "$GOOD_TEST"
  if run_sync "$dir/prod.env" "$dir/backups-prod" "$dir/prod.log" --yes >"$dir/prod.out" 2>"$dir/prod.err"; then
    echo "production host was accepted as the target" >&2
    return 1
  fi
  no_destructive "$dir/prod.log"

  write_env "$dir/port.env" "postgresql://gadgeto:gadgeto@localhost:5433/gadgeto" "$GOOD_TEST"
  if run_sync "$dir/port.env" "$dir/backups-port" "$dir/port.log" --yes >"$dir/port.out" 2>"$dir/port.err"; then
    echo "docker mirror port was accepted" >&2
    return 1
  fi
  no_destructive "$dir/port.log"
}

# 4. Backup creation failure does not start restore.
case_backup_command_fails() {
  local dir="$WORK/dumpfail"
  mkdir -p "$dir/backups"
  printf 'KEEPME\n' >"$dir/backups/old_manual.dump"
  write_env "$dir/env" "$GOOD_DB" "$POISON_TEST"
  local rc=0
  GADGETO_TEST_DUMP_RC=17 run_sync "$dir/env" "$dir/backups" "$dir/log" --yes >"$dir/out" 2>"$dir/err" || rc=$?
  [[ "$rc" -eq 17 ]]
  no_destructive "$dir/log"
  if grep -F 'mode=restore' "$dir/log" >/dev/null; then
    echo "pg_restore into the database ran after a failed backup" >&2
    return 1
  fi
  grep -F 'KEEPME' "$dir/backups/old_manual.dump" >/dev/null
  grep -F 'Local database was not modified' "$dir/err" >/dev/null
}

# 5. Corrupt backup does not start restore.
case_corrupt_backup() {
  local dir="$WORK/corrupt"
  mkdir -p "$dir/backups"
  printf 'KEEPME\n' >"$dir/backups/old_manual.dump"
  write_env "$dir/env" "$GOOD_DB" "$POISON_TEST"
  local rc=0
  GADGETO_TEST_DUMP_CONTENT='CORRUPT' run_sync "$dir/env" "$dir/backups" "$dir/log" --yes >"$dir/out" 2>"$dir/err" || rc=$?
  [[ "$rc" -ne 0 ]]
  no_destructive "$dir/log"
  if grep -F 'mode=restore' "$dir/log" >/dev/null; then
    echo "pg_restore into the database ran after a corrupt backup" >&2
    return 1
  fi
  grep -F 'KEEPME' "$dir/backups/old_manual.dump" >/dev/null
  grep -F 'was not modified' "$dir/err" >/dev/null
  [[ "$(glob_count "$dir/backups/gadgeto_pre_sync_*.dump")" -eq 0 ]]
}

# 7. pg_restore failure keeps both dumps and prints rollback instructions.
case_restore_failure() {
  local dir="$WORK/restorefail"
  mkdir -p "$dir/backups"
  printf 'KEEPME\n' >"$dir/backups/old_manual.dump"
  write_env "$dir/env" "$GOOD_DB" "$POISON_TEST"
  local rc=0
  GADGETO_TEST_RESTORE_RC=1 run_sync "$dir/env" "$dir/backups" "$dir/log" --yes >"$dir/out" 2>"$dir/err" || rc=$?
  [[ "$rc" -eq 1 ]]
  assert_order "$dir/log"
  grep -F 'Do not start them again' "$dir/err" >/dev/null
  grep -F 'may be empty or only partly restored' "$dir/err" >/dev/null
  grep -F 'gadgeto_pre_sync_' "$dir/err" >/dev/null
  grep -F 'gadgeto_prod_dump_' "$dir/err" >/dev/null
  grep -F 'pg_restore -h localhost' "$dir/err" >/dev/null
  [[ "$(glob_count "$dir/backups/gadgeto_pre_sync_*.dump")" -eq 1 ]]
  [[ "$(glob_count "$dir/backups/gadgeto_prod_dump_*.dump")" -eq 1 ]]
  grep -F 'VALID DUMP' "$dir/backups"/gadgeto_pre_sync_*.dump >/dev/null
  grep -F 'VALID DUMP' "$dir/backups"/gadgeto_prod_dump_*.dump >/dev/null
  grep -F 'KEEPME' "$dir/backups/old_manual.dump" >/dev/null
}

# 9. --test-db selects gadgeto_test and ignores an illegal DATABASE_URL.
case_test_db_flag() {
  local dir="$WORK/testdb"
  mkdir -p "$dir/backups"
  write_env "$dir/env" "$POISON_DB" "$GOOD_TEST"
  local out
  out=$(run_sync "$dir/env" "$dir/backups" "$dir/log" --yes --test-db)
  assert_order "$dir/log"
  grep -E '^DESTRUCTIVE db=gadgeto_test user=gadgeto_test$' "$dir/log" >/dev/null
  if grep -E '^DESTRUCTIVE db=gadgeto user=gadgeto$' "$dir/log" >/dev/null; then
    echo "--test-db modified gadgeto" >&2
    return 1
  fi
  grep -F "source:                TEST_DATABASE_URL" <<<"$out" >/dev/null
  [[ "$(glob_count "$dir/backups/gadgeto_test_pre_sync_*.dump")" -eq 1 ]]
  [[ "$(glob_count "$dir/backups/gadgeto_pre_sync_*.dump")" -eq 0 ]]
}

# Database gadgeto is owned by gadgeto_test. Schema reset uses that role.
# pg_restore still runs as the application role gadgeto.
case_owner_is_test_role() {
  local dir="$WORK/owner"
  mkdir -p "$dir/backups"
  write_env "$dir/env" "$GOOD_DB" "$GOOD_TEST"
  local out
  out=$(GADGETO_TEST_DB_OWNER=gadgeto_test run_sync "$dir/env" "$dir/backups" "$dir/log" --yes)
  assert_order "$dir/log"
  grep -E '^DESTRUCTIVE db=gadgeto user=gadgeto_test$' "$dir/log" >/dev/null
  grep -F 'PGRESTORE mode=restore db=gadgeto user=gadgeto ' "$dir/log" >/dev/null
  grep -F 'database owner: gadgeto_test' <<<"$out" >/dev/null
}

# A remote TEST_DATABASE_URL must not be used to reset the local schema.
case_owner_password_not_taken_from_production() {
  local dir="$WORK/owner-poison"
  mkdir -p "$dir"
  write_env "$dir/env" "$GOOD_DB" "$POISON_TEST"
  local rc=0
  GADGETO_TEST_DB_OWNER=gadgeto_test run_sync "$dir/env" "$dir/backups" "$dir/log" --yes >"$dir/out" 2>"$dir/err" || rc=$?
  [[ "$rc" -ne 0 ]]
  no_destructive "$dir/log"
  grep -F 'ALTER DATABASE gadgeto OWNER TO gadgeto' "$dir/err" >/dev/null
  grep -F 'Local database was not modified' "$dir/err" >/dev/null
}

# Confirmation is still required, and --help does not touch a database.
case_confirmation_and_help() {
  local dir="$WORK/confirm"
  mkdir -p "$dir"
  write_env "$dir/env" "$GOOD_DB" "$GOOD_TEST"
  local rc=0
  run_sync "$dir/env" "$dir/backups" "$dir/log" >"$dir/out" 2>"$dir/err" || rc=$?
  [[ "$rc" -eq 2 ]]
  no_destructive "$dir/log"
  help_out=$(PATH="$BIN:$PATH" bash "$SCRIPT" --help)
  grep -F 'DATABASE_URL' <<<"$help_out" >/dev/null
  grep -F 'gadgeto_test' <<<"$help_out" >/dev/null
}

run_named() {
  local name=$1
  shift
  if "$@"; then
    pass "$name"
  else
    fail "$name"
  fi
}

run_named "default target is DATABASE_URL gadgeto and backup precedes drop" case_default_database_url
run_named "rejects non-local host, wrong database name, and mirror port" case_rejects_bad_target
run_named "failed backup does not start restore" case_backup_command_fails
run_named "corrupt backup does not start restore" case_corrupt_backup
run_named "pg_restore failure prints rollback and keeps dumps" case_restore_failure
run_named "--test-db targets gadgeto_test" case_test_db_flag
run_named "schema reset uses the database owner role" case_owner_is_test_role
run_named "refuses a non-local owner password" case_owner_password_not_taken_from_production
run_named "refuses to run without confirmation" case_confirmation_and_help

if [[ "$FAILURES" -ne 0 ]]; then
  printf '%s test group(s) failed\n' "$FAILURES" >&2
  exit 1
fi
printf 'all sync-production-db checks passed\n'
