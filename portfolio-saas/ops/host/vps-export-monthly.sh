#!/usr/bin/env bash
# Export closed calendar-month slices as zstd-compressed CSVs (DuckDB/Polars readable forever)
# into /var/backups/parquet/<dataset>/<YYYY-MM>.csv.zst with SHA256SUMS.
set -Eeuo pipefail

MONTH="${1:-$(date -u -d "last month" +%Y-%m)}"
START_TS="${MONTH}-01T00:00:00Z"
END_TS="$(date -u -d "${MONTH}-01 +1 month" +%Y-%m-01T00:00:00Z)"
OUT_ROOT="/var/backups/parquet"
MIN_FREE_KB=$((10 * 1024 * 1024))

# Cron keeps only a log line, so a failure has to say so itself.
app_dir="${PORTFOLIO_DIR:-/opt/apps/portfolio-repo/portfolio-saas}"
alert_on_failure() {
  local rc=$?
  ((rc == 0)) || python3 "${app_dir}/scripts/host_alert.py" --env-file "${app_dir}/.env.production" \
    --compose-file "${app_dir}/docker-compose.prod.yml" export-failed \
    "monthly export for ${MONTH} did not finish. Run it again: /usr/local/sbin/vps-export-monthly.sh ${MONTH}" || true
  exit "${rc}"
}
trap alert_on_failure EXIT

# The guard writes "SOFT n" or "STOPPED n" (never THROTTLED, which this used to
# look for). Cron starts this once a month and nothing retries it, so wait for a
# calmer server instead of silently losing the month.
throttled() { grep -Eqs '^(SOFT|STOPPED)' "${THROTTLE_STATE_FILE:-/run/vps-throttle.state}"; }
for ((i = 0; i < ${EXPORT_WAIT_MINUTES:-120}; i++)); do
  throttled || break
  sleep 60
done
if throttled; then
  echo "$(date -u +%FT%TZ) SKIP_EXPORT ${MONTH} server still under pressure" >&2
  exit 1
fi

avail_kb="$(df -Pk / | awk 'NR==2 {print $4}')"
if (( avail_kb < MIN_FREE_KB )); then
  echo "$(date -u +%FT%TZ) SKIP_EXPORT low disk (${avail_kb} KB)" >&2
  exit 1
fi

export_pg() {
  local container="$1" user="$2" db="$3" dataset="$4" query="$5"
  local dir="${OUT_ROOT}/${dataset}"
  local dest="${dir}/${MONTH}.csv.zst"
  mkdir -p "${dir}"
  docker exec "${container}" psql -U "${user}" -d "${db}" -c "\copy (${query}) TO STDOUT WITH (FORMAT csv, HEADER true)" \
    | zstd -T2 -9 -q -f -o "${dest}"
  sha256sum "${dest}" > "${dest}.sha256"
  echo "$(date -u +%FT%TZ) EXPORT_OK ${dataset}/${MONTH}.csv.zst $(du -h "${dest}" | cut -f1)"
}

export_pg portfolio-saas-db-1 portfolio portfolio portfolio_derivatives \
  "SELECT * FROM marketdata_derivativesnapshot WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg portfolio-saas-db-1 portfolio portfolio portfolio_markets \
  "SELECT * FROM marketdata_marketsnapshot WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg bama-postgres postgres bama_saas bama_prices \
  "SELECT * FROM market_priceobservation WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg portfolio-saas-db-1 portfolio portfolio datamoat_crypto \
  "SELECT * FROM datamoat.crypto_market_snapshot WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg portfolio-saas-db-1 portfolio portfolio datamoat_tgju \
  "SELECT * FROM datamoat.tgju_indicator_snapshot WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg portfolio-saas-db-1 portfolio portfolio datamoat_sheypoor_cars \
  "SELECT * FROM datamoat.sheypoor_car_listing WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
export_pg portfolio-saas-db-1 portfolio portfolio datamoat_sheypoor_realestate \
  "SELECT * FROM datamoat.sheypoor_realestate_listing WHERE observed_at >= '${START_TS}' AND observed_at < '${END_TS}'"
