#!/usr/bin/env bash
# Restore an encrypted dump into a throwaway database, check the key tables,
# then drop the database. Runs in CI on synthetic data (restore-test.yml), and
# by hand on a rented machine for a real dump. Never on the production server:
# it needs about 40 GB free. Steps: docs/BACKUP-RUNBOOK.md
#
#   restore_check.sh <file.dump.enc>
#
# Required: BACKUP_PASSPHRASE_FILE, and PGHOST/PGUSER/PGPASSWORD for a superuser
#           on a server with the SAME TimescaleDB version as production.
# Optional: COMPARE_DB  a source database on the same server; every key table
#                       must then match it row for row. Small databases only.
set -Eeuo pipefail

fail() { echo "restore check FAILED: $*" >&2; exit 1; }

dump="${1:-}"
[[ -s "${dump}" ]] || fail "usage: $0 <file.dump.enc>"
[[ -r "${BACKUP_PASSPHRASE_FILE:-}" ]] || fail "BACKUP_PASSPHRASE_FILE is missing or unreadable"
[[ -n "${PGHOST:-}" ]] || fail "PGHOST is not set; name the throwaway server explicitly"

if [[ -s "${dump}.sha256" ]]; then
  [[ "$(sha256sum "${dump}" | awk '{print $1}')" == "$(awk 'NR==1 {print $1}' "${dump}.sha256")" ]] \
    || fail "checksum mismatch"
  echo "ok  checksum"
else
  echo "note: no .sha256 file beside the dump; checksum not checked" >&2
fi

# Always a fresh name, so an existing database can never be the target.
db="restore_check_$(date +%s)_$$"
q() { psql -X -At -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }
[[ "$(q postgres "SELECT 1 FROM pg_roles WHERE rolname = 'portfolio'")" == 1 ]] \
  || fail "the user \"portfolio\" is missing on this server; a dump names it as the owner of TimescaleDB's jobs"
trap 'dropdb --if-exists --force "${db}" >/dev/null 2>&1 || echo "note: could not drop ${db}" >&2' EXIT
createdb -T template0 "${db}"

# TimescaleDB's documented order: extension, pre_restore, restore, post_restore.
q "${db}" "CREATE EXTENSION timescaledb" >/dev/null 2>&1 || fail "TimescaleDB is not available on this server"
q "${db}" "SELECT timescaledb_pre_restore()" >/dev/null
openssl enc -d -aes-256-cbc -pbkdf2 -iter 310000 -pass "file:${BACKUP_PASSPHRASE_FILE}" -in "${dump}" \
  | pg_restore --exit-on-error --no-owner --no-acl -d "${db}" \
  || fail "decrypt or restore failed (wrong passphrase, damaged file, or a different TimescaleDB version)"
q "${db}" "SELECT timescaledb_post_restore()" >/dev/null
echo "ok  restored"

tables=(
  django_migrations accounts_user portfolio_account portfolio_asset portfolio_holding
  portfolio_ledgerentry portfolio_price portfolio_snapshot
  marketdata_marketcandle marketdata_stocktransactiontick
)
fingerprint="count(*) || ' ' || coalesce(md5(string_agg(t::text, '|' ORDER BY t::text)), '-')"
for table in "${tables[@]}"; do
  rows="$(q "${db}" "SELECT count(*) FROM ${table}")" || fail "${table} is missing or unreadable"
  (( rows > 0 )) || fail "${table} is empty"
  if [[ -n "${COMPARE_DB:-}" ]]; then
    [[ "$(q "${db}" "SELECT ${fingerprint} FROM ${table} t")" == "$(q "${COMPARE_DB}" "SELECT ${fingerprint} FROM ${table} t")" ]] \
      || fail "${table} differs from the source"
  fi
  echo "ok  ${table}: ${rows} rows"
done

# Rows alone would also pass on a plain table. Check it is still a hypertable
# whose old days are compressed, since that is what keeps the disk small.
compressed="$(q "${db}" "SELECT count(*) FROM timescaledb_information.chunks
  WHERE hypertable_name = 'marketdata_stocktransactiontick' AND is_compressed")"
(( compressed > 0 )) || fail "the tick table has no compressed chunks after the restore"
echo "ok  tick table: ${compressed} compressed chunks"
echo "restore check passed: $(basename "${dump}")"
