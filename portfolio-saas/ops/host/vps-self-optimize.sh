#!/usr/bin/env bash
# Weekly VPS self-optimization:
# 1. Compacts TimescaleDB compressed chunk shells > 1 MB via VACUUM FULL
# 2. Online REINDEX CONCURRENTLY + ANALYZE on high-churn/prune tables (zero write lock)
# 3. Prunes stopped containers, unused Docker images (>72h, never the two newest
#    of a release image), build cache (>168h)
# 4. Cleans apt cache, old runner _diag logs (>7d), and vacuums journals to 32M
set -Eeuo pipefail

ts="$(date -u +%FT%TZ)"
avail_before="$(df -Pk / | awk 'NR==2 {print $4}')"

p_user="$(docker exec portfolio-saas-db-1 printenv POSTGRES_USER)"
p_db="$(docker exec portfolio-saas-db-1 printenv POSTGRES_DB)"
chunks_compacted=0
while IFS= read -r fqname; do
  [[ -n "${fqname}" ]] || continue
  docker exec portfolio-saas-db-1 psql -U "${p_user}" -d "${p_db}" -q -c "VACUUM FULL ${fqname};"
  chunks_compacted=$((chunks_compacted + 1))
done < <(docker exec portfolio-saas-db-1 psql -U "${p_user}" -d "${p_db}" -t -A -c "
  SELECT c.chunk_schema || '.' || c.chunk_name
  FROM timescaledb_information.chunks c
  JOIN pg_stat_user_tables s ON s.schemaname = c.chunk_schema AND s.relname = c.chunk_name
  WHERE c.is_compressed = true AND pg_total_relation_size(s.relid) > 1048576
  ORDER BY pg_total_relation_size(s.relid) DESC;
")

# 2. Online index compaction on prune/retention-churned tables
for tbl in history_adobservation ml_adprediction analytics_dailyinventorysnapshot; do
  docker exec bama-postgres psql -U postgres -d bama_saas -q -c "REINDEX TABLE CONCURRENTLY public.${tbl};" || true
  docker exec bama-postgres psql -U postgres -d bama_saas -q -c "VACUUM (PARALLEL 0, ANALYZE) public.${tbl};" || true
done
docker exec portfolio-saas-db-1 psql -U "${p_user}" -d "${p_db}" -q -c "REINDEX TABLE CONCURRENTLY public.marketdata_workflowrun;" || true
docker exec portfolio-saas-db-1 psql -U "${p_user}" -d "${p_db}" -q -c "VACUUM (PARALLEL 0, ANALYZE) public.marketdata_workflowrun;" || true

# 3. Prune unused Docker objects
# In an emergency the guard stops the background workers and starts them again
# later. Pruning then would delete them, and the guard could not bring them back.
if ! grep -qs '^STOPPED' "${THROTTLE_STATE_FILE:-/run/vps-throttle.state}"; then
  docker container prune -f >/dev/null 2>&1 || true
fi
# `prune -a` takes every image no container uses, so three days after a release it
# also took the release before it and the dependency images, and rolling back
# needed a download. A container that is only created, never started, protects its
# image: hold the two newest of each release image until the prune is done. (Two
# images, not two tags: an unchanged frontend gets a new tag on every release.)
held=()
trap '((${#held[@]} == 0)) || docker rm -v "${held[@]}" >/dev/null 2>&1 || true' EXIT
images="$(docker images --format '{{.CreatedAt}}\t{{.Repository}}\t{{.Tag}}\t{{.ID}}' | sort -r)"
while read -r image; do
  if id="$(docker create --pull never "${image}" true 2>/dev/null)"; then held+=("${id}"); fi
done < <(awk -F'\t' '$2 ~ "^(ghcr.io/parhambeik|local)/" && !known[$2, $4]++ && ++seen[$2] <= 2 {print $4}' <<<"${images}")
docker image prune -a --filter "until=72h" -f >/dev/null 2>&1 || true
# Newer Docker versions leave a kept image only one of its names. A roll back looks
# for the release's own name, so give them back.
while IFS=$'\t' read -r _ repo tag image; do
  docker image inspect "${repo}:${tag}" >/dev/null 2>&1 || docker tag "${image}" "${repo}:${tag}" 2>/dev/null || true
done < <(grep -v '<none>' <<<"${images}" || true)
docker builder prune -a --filter "until=168h" -f >/dev/null 2>&1 || true

# 4. Host caches, runner logs (>7d), and systemd journals
apt-get clean >/dev/null 2>&1 || true
find /opt/gh-runners/*/_diag -type f -mtime +7 -delete 2>/dev/null || true
journalctl --rotate >/dev/null 2>&1 || true
journalctl --vacuum-size=32M >/dev/null 2>&1 || true

avail_after="$(df -Pk / | awk 'NR==2 {print $4}')"
use_pct="$(df -P / | awk 'NR==2 {print $5}')"
reclaimed_mb=$(( (avail_after - avail_before) / 1024 ))
echo "${ts} ok chunks_compacted=${chunks_compacted} reclaimed_mb=${reclaimed_mb} avail_mb=$((avail_after / 1024)) disk_use=${use_pct}"
