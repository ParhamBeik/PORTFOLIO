#!/usr/bin/env bash
# Daily 1-copy rolling encrypted PostgreSQL backup for Portfolio and Bama.
set -Eeuo pipefail

BACKUP_ROOT="${BACKUP_ROOT:-/var/backups}"
MIN_FREE_KB="${MIN_FREE_KB:-10485760}" # 10 GiB minimum free disk before dump
STAMP="$(TZ=Asia/Tehran date +%F)"
TS_UTC="$(date -u +%FT%TZ)"

mkdir -p "${BACKUP_ROOT}/portfolio" "${BACKUP_ROOT}/bama"
exec 9>"${BACKUP_ROOT}/.backup.lock"
flock -n 9 || { echo "${TS_UTC} backup already running"; exit 0; }

# Cron keeps only a log line, so a failure has to say so itself.
app_dir="${PORTFOLIO_DIR:-/opt/apps/portfolio-repo/portfolio-saas}"
alert_on_failure() {
  local rc=$?
  ((rc == 0)) || python3 "${app_dir}/scripts/host_alert.py" --env-file "${app_dir}/.env.production" \
    --compose-file "${app_dir}/docker-compose.prod.yml" backup-failed \
    "nightly backup stopped at: ${step}. Yesterday's copy is kept. Details: /var/log/vps-backup.log" || true
  exit "${rc}"
}
trap alert_on_failure EXIT
step="checking free disk"

avail_kb="$(df -Pk "${BACKUP_ROOT}" | awk 'NR==2 {print $4}')"
if (( avail_kb < MIN_FREE_KB )); then
  msg="SKIPPED: free disk $((avail_kb / 1024)) MB < $((MIN_FREE_KB / 1024)) MB threshold"
  echo "${TS_UTC} ${msg}" | tee -a /var/log/vps-backup.log >&2
  exit 1
fi

backup_one() {
  local app="$1" container="$2" db_user="$3" db_name="$4" pass_file="$5" min_tables="$6"
  local dir="${BACKUP_ROOT}/${app}"
  local dest="${dir}/daily-${STAMP}.dump.enc"
  local partial="${dest}.partial"

  [[ -r "${pass_file}" ]] || { echo "missing passphrase ${pass_file}" >&2; return 1; }

  if [[ ! -s "${dest}" ]]; then
    docker exec "${container}" sh -c "exec pg_dump --format=custom --compress=zstd:9 --no-owner --no-acl -U \"${db_user}\" -d \"${db_name}\"" \
      | openssl enc -aes-256-cbc -salt -pbkdf2 -iter 310000 -pass "file:${pass_file}" -out "${partial}"
    mv -f "${partial}" "${dest}"
  fi

  # Read the whole file back, not only its table of contents: that sits at the
  # start, so half a file used to pass. Counts the tables whose rows came out.
  # About 3 minutes for Portfolio (measured 2026-12-23: 3.96 GB, 39.9 GB unpacked).
  local tables
  if ! tables="$(nice -n 19 openssl enc -d -aes-256-cbc -pbkdf2 -iter 310000 -pass "file:${pass_file}" -in "${dest}" \
      | docker exec -i "${container}" nice -n 19 pg_restore -f - \
      | LC_ALL=C nice -n 19 grep -c '^COPY .* FROM stdin;$')" || (( tables < min_tables )); then
    mv -f "${dest}" "${dest}.rejected"
    echo "${TS_UTC} ${app} FAILED verification: ${tables:-0} readable tables, at least ${min_tables} expected" >&2
    return 1
  fi

  sha256sum "${dest}" > "${dest}.sha256"

  # Keep strictly the 1 newest verified dump (delete older daily/weekly/rejected files)
  find "${dir}" -maxdepth 1 -type f \( -name 'daily-*.dump.enc*' -o -name 'weekly-*.dump.enc*' \) \
    ! -name "daily-${STAMP}.dump.enc" ! -name "daily-${STAMP}.dump.enc.sha256" -delete

  local size_bytes size_human sha
  size_bytes="$(stat -c '%s' "${dest}")"
  size_human="$(du -h "${dest}" | cut -f1)"
  sha="$(cut -d' ' -f1 "${dest}.sha256" | cut -c1-16)"
  echo "${TS_UTC} ${app} OK file=${dest} size=${size_human} tables=${tables} sha256=${sha}..." | tee -a /var/log/vps-backup.log
  printf '{"app":"%s","status":"ok","timestamp":"%s","file":"%s","size_bytes":%s,"size_human":"%s","tables":%s,"sha256_prefix":"%s"}\n' \
    "${app}" "${TS_UTC}" "${dest}" "${size_bytes}" "${size_human}" "${tables}" "${sha}" > "${dir}/latest-status.json"
}

step="reading database names"
p_user="$(docker exec portfolio-saas-db-1 printenv POSTGRES_USER)"
p_db="$(docker exec portfolio-saas-db-1 printenv POSTGRES_DB)"
b_user="$(docker exec bama-postgres printenv POSTGRES_USER)"
b_db="$(docker exec bama-postgres printenv POSTGRES_DB)"

step="Portfolio database"
backup_one "portfolio" "portfolio-saas-db-1" "${p_user}" "${p_db}" "/root/.portfolio_backup_passphrase" 40
step="Bama database"
backup_one "bama"      "bama-postgres"       "${b_user}" "${b_db}" "/root/.bama_backup_passphrase"      15
step="writing the status files"

{
  echo "=== VPS Encrypted Backups (1-copy rolling retention) ==="
  echo "Last updated: ${TS_UTC}"
  for app in portfolio bama; do
    if [[ -f "${BACKUP_ROOT}/${app}/latest-status.json" ]]; then
      cat "${BACKUP_ROOT}/${app}/latest-status.json"
    fi
  done
  echo "--- Files on disk ---"
  ls -lh "${BACKUP_ROOT}/portfolio"/daily-*.dump.enc* "${BACKUP_ROOT}/bama"/daily-*.dump.enc* 2>/dev/null
} > "${BACKUP_ROOT}/STATUS.txt"

jq -s '{updated_at: (now | todateiso8601), backups: .}' \
  "${BACKUP_ROOT}/portfolio/latest-status.json" \
  "${BACKUP_ROOT}/bama/latest-status.json" > "${BACKUP_ROOT}/status.json" 2>/dev/null || \
  cat "${BACKUP_ROOT}/portfolio/latest-status.json" "${BACKUP_ROOT}/bama/latest-status.json" > "${BACKUP_ROOT}/status.json"
