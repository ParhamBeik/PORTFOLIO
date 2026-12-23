#!/usr/bin/env bash
# Prove that a real backup comes back, on a machine too full for a whole restore.
#
#   rehearse_restore.sh <file.dump.enc>
#
# 1. Reads the dump from start to end and counts every row in it.
# 2. Restores it into a throwaway database container with no network: the full
#    structure, and the rows of every table except the big market-data ones named
#    in SKIP. Those hold public data that can be downloaded again; everything a
#    member typed in is restored.
# 3. Compares row counts, then deletes the container and its data.
#
# It never connects to the live database, and prints table names and counts only.
# On the production server it takes about 10 minutes and under 3 GB of disk; it
# refuses to start without room to spare. Whole restore: docs/BACKUP-RUNBOOK.md
#
# Required: BACKUP_PASSPHRASE_FILE
set -Eeuo pipefail

fail() { echo "restore rehearsal FAILED: $*" >&2; exit 1; }
dump="${1:-}"
[[ -s "${dump}" ]] || fail "usage: $0 <file.dump.enc>"
[[ -r "${BACKUP_PASSPHRASE_FILE:-}" ]] || fail "BACKUP_PASSPHRASE_FILE is missing or unreadable"

# The server's guard stops the background workers at 85% disk or 450 MB memory.
disk_used="$(df -P /var/lib/docker | awk 'NR==2 {print $5+0}')"
memory_mb="$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo)"
(( disk_used <= ${MAX_DISK_PERCENT:-81} )) || fail "the disk is ${disk_used}% full; not starting"
(( memory_mb >= 1400 )) || fail "only ${memory_mb} MB of memory is free; not starting"

# Same version and user name as production, or the dump does not load.
image="timescale/timescaledb:2.17.2-pg16"
box="restore-rehearsal-$$"
work="$(mktemp -d)"
trap 'docker rm -f -v "${box}" >/dev/null 2>&1 || true; rm -rf "${work}"' EXIT
# Counting the tick table locks its 2,459 child tables and their 9,836 indexes at
# once (measured 2026-12-23). The default of 64 ran out of room for that.
docker run -d --name "${box}" --network none --memory 768m --cpus 1 --cpu-shares 64 \
  -e POSTGRES_USER=portfolio -e POSTGRES_HOST_AUTH_METHOD=trust "${image}" \
  -c shared_buffers=128MB -c max_locks_per_transaction=1024 -c max_wal_size=256MB -c fsync=off -c autovacuum=off >/dev/null
inside() { docker exec -i "${box}" nice -n 19 "$@"; }
q() { inside psql -X -At -v ON_ERROR_STOP=1 -U portfolio -d "${2:-rehearsal}" -c "$1" </dev/null; }
decrypt() {
  nice -n 19 openssl enc -d -aes-256-cbc -pbkdf2 -iter 310000 -pass "file:${BACKUP_PASSPHRASE_FILE}" -in "${dump}"
}
# The image starts PostgreSQL once to set itself up, then again for real. Only
# the second one is process 1.
for attempt in $(seq 60); do
  [[ "$(docker exec "${box}" cat /proc/1/comm 2>/dev/null)" == postgres ]] && q "SELECT 1" postgres >/dev/null 2>&1 && break
  [[ "${attempt}" != 60 ]] || fail "the throwaway database did not start"
  sleep 1
done

echo "ok  throwaway database started, $(q "SHOW shared_memory_size" postgres) of its 768 MB is shared memory"

began="${SECONDS}"
decrypt | inside pg_restore -f - | LC_ALL=C nice -n 19 awk '
  copying && $0 == "\\." { print table, rows; copying = 0; next }
  copying { rows++; next }
  /^COPY / { table = $2; rows = 0; copying = 1 }' >"${work}/rows" \
  || fail "the dump cannot be read to its end (damaged file or wrong passphrase)"
echo "ok  read to the end in $((SECONDS - began)) s: $(wc -l <"${work}/rows") tables, $(awk '{n += $2} END {printf "%d", n}' "${work}/rows") stored rows"

# Chunk tables hold ticks and market snapshots.
SKIP='(_timescaledb_internal (_hyper_|compress_hyper_)[^ ]*|public marketdata_(codal[^ ]*|marketcandle|dailystockhistory|reallegalhistory))'
# pg_restore stops reading once it has the list, so openssl's exit is not a fault.
{ decrypt 2>/dev/null || true; } | inside pg_restore --list >"${work}/all"
grep -vE " TABLE DATA ${SKIP} " "${work}/all" >"${work}/list"
docker exec -i "${box}" sh -c 'cat >/tmp/list' <"${work}/list"

began="${SECONDS}"
q "CREATE DATABASE rehearsal TEMPLATE template0" postgres >/dev/null
q "CREATE EXTENSION timescaledb" >/dev/null 2>&1 || fail "TimescaleDB is not available"
q "SELECT timescaledb_pre_restore()" >/dev/null
decrypt | inside pg_restore --exit-on-error --no-owner --no-acl -L /tmp/list -U portfolio -d rehearsal \
  || fail "the restore stopped with an error"
q "SELECT timescaledb_post_restore()" >/dev/null
echo "ok  restored in $((SECONDS - began)) s, database size $(q "SELECT pg_size_pretty(pg_database_size('rehearsal'))")"

checked=0 differing=0
while read -r table; do
  want="$(awk -v t="public.${table}" '$1 == t {print $2}' "${work}/rows")"
  got="$(q "SELECT count(*) FROM public.${table}")" || fail "could not count ${table} (the database's own error is above)"
  checked=$((checked + 1))
  if [[ "${got}" != "${want}" ]]; then
    differing=$((differing + 1))
    echo "DIFFERS  ${table}: ${want:-no} rows in the dump, ${got} restored" >&2
  elif [[ "${table}" =~ ^(accounts_|portfolio_) ]]; then
    echo "ok  ${table}: ${got} rows"
  fi
done < <(awk '/ TABLE DATA public / {print $7}' "${work}/list" | sort)
(( differing == 0 )) || fail "${differing} of ${checked} tables differ from the dump"
for table in accounts_user portfolio_account portfolio_holding portfolio_ledgerentry portfolio_snapshot; do
  [[ "$(q "SELECT EXISTS (SELECT FROM ${table})")" == t ]] || fail "${table} is empty"
done
echo "ok  ${checked} of ${checked} restored tables match the dump row for row count"
echo "not loaded, only read: $(grep -cE " TABLE DATA ${SKIP} " "${work}/all") market-data tables"
echo "restore rehearsal passed: $(basename "${dump}")"
