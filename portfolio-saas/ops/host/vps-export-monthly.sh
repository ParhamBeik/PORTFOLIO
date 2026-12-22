#!/usr/bin/env bash
# Export closed calendar-month slices as zstd-compressed CSVs (DuckDB/Polars readable forever)
# into /var/backups/parquet/<dataset>/<YYYY-MM>.csv.zst with SHA256SUMS.
set -Eeuo pipefail

MONTH="${1:-$(date -u -d "last month" +%Y-%m)}"
START_TS="${MONTH}-01T00:00:00Z"
END_TS="$(date -u -d "${MONTH}-01 +1 month" +%Y-%m-01T00:00:00Z)"
OUT_ROOT="/var/backups/parquet"
MIN_FREE_KB=$((10 * 1024 * 1024))

if [[ -f /run/vps-throttle.state ]] && grep -q "^THROTTLED" /run/vps-throttle.state; then
  echo "$(date -u +%FT%TZ) SKIP_EXPORT throttled"
  exit 0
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
