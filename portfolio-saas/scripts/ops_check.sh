#!/usr/bin/env bash
set -Eeuo pipefail

project_dir="${PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
env_file="${ENV_FILE:-${project_dir}/.env.production}"
# Below the 85% at which vps-throttle-guard.sh stops the background workers, so
# the warning comes while there is still time to act.
disk_limit="${DISK_USAGE_THRESHOLD_PERCENT:-80}"
compose=(docker compose -f "${project_dir}/docker-compose.prod.yml" --env-file "${env_file}")
failures=()

disk_used="$(df -P "${project_dir}" | awk 'NR==2 {gsub("%","",$5); print $5}')"
((disk_used < disk_limit)) || failures+=("disk usage ${disk_used}%")

# Every long-running service in docker-compose.prod.yml, i.e. the ones carrying
# `restart: unless-stopped`. `migrate` is deliberately absent: it is `restart:
# "no"` and is SUPPOSED to have exited by the time this runs.
#
# The line here used to be `"${compose[@]}" ps --status running >/dev/null ||
# failures+=(...)`, which can never fail. `docker compose ps` exits 0 whether it
# lists eight containers or none -- an empty result set is not an error to it --
# so the `||` branch was unreachable and this hourly check reported a completely
# dead stack as healthy. Verified against docker compose v29.7.2: a project with
# zero running containers still exits 0.
#
# Asking for the names and looking for each one turns that into a real
# assertion, and names the service that is actually down instead of saying
# "container health check failed" about all eight.
expected_services=(db redis broker minio backend celery_worker_live celery_beat frontend)
throttle_state_file="${THROTTLE_STATE_FILE:-/run/vps-throttle.state}"
throttle_state=""
if [[ -f "${throttle_state_file}" ]]; then
  read -r throttle_state _ < "${throttle_state_file}" || true
fi
archive_worker_enabled="$(awk -F= '$1=="ARCHIVE_WORKER_ENABLED"{print $2; exit}' "${env_file}")"
codal_worker_enabled="$(awk -F= '$1=="CODAL_WORKER_ENABLED"{print $2; exit}' "${env_file}")"
# The host guard (ops/host/vps-throttle-guard.sh) stops the background workers in
# a memory/disk emergency. Report that once, as what it is, instead of three
# "service is not running" lines; core services still alert unconditionally.
if [[ "${throttle_state}" == "STOPPED" ]]; then
  failures+=("the server ran short of memory or disk, so background workers are stopped until it recovers")
else
  expected_services+=(celery_worker_quant)
  if [[ "${archive_worker_enabled:-1}" == "1" ]]; then
    expected_services+=(celery_worker_archive)
  fi
  if [[ "${codal_worker_enabled:-1}" == "1" ]]; then
    expected_services+=(celery_worker_codal)
  fi
fi
service_failures=()
check_services() {
  local running unhealthy service
  running="$("${compose[@]}" ps --status running --services 2>/dev/null || true)"
  # "Up" is not enough: a hung worker keeps running and fails its health check.
  unhealthy="$("${compose[@]}" ps --format '{{.Service}} {{.Health}}' 2>/dev/null | awk '$2=="unhealthy"{print $1}' || true)"
  service_failures=()
  for service in "${expected_services[@]}"; do
    if ! grep -qx -- "${service}" <<<"${running}"; then
      service_failures+=("service ${service} is not running")
    elif grep -qx -- "${service}" <<<"${unhealthy}"; then
      service_failures+=("service ${service} is running but not responding")
    fi
  done
}

# deploy.sh holds an exclusive lock on the env file from start to finish, and
# stops most services in between. The probe lets go at once, so it cannot make
# a release that starts a moment later fail.
release_running() {
  local rc=0
  flock -n -s "${env_file}" true || rc=$?
  ((rc == 1))
}
release_marker="${RELEASE_MARKER:-/run/portfolio-ops-check.release}"

# Ask about the release before looking at the services: one that ends in between
# then still explains what is stopped.
releasing=0
if release_running; then releasing=1; fi
check_services
if ((${#service_failures[@]} && releasing == 0)); then
  # A release may have started just now, or a service is restarting: look again.
  sleep "${RECHECK_SECONDS:-15}"
  if release_running; then releasing=1; fi
  check_services
fi
if ((releasing)); then
  # Still releasing at the next hourly check means it is stuck, not slow.
  if [[ -e "${release_marker}" ]]; then
    failures+=("a release has been running for over an hour" "${service_failures[@]}")
  else
    touch "${release_marker}"
    ((${#service_failures[@]} == 0)) || echo "release in progress: ignoring ${#service_failures[@]} stopped services" >&2
  fi
else
  rm -f "${release_marker}"
  failures+=("${service_failures[@]}")
fi

# Encrypted daily backups (vps-backup.sh) must exist, be non-empty, and be < 36h old.
for d in /var/backups/portfolio /var/backups/bama; do
  [[ -n "$(find "$d" -name "daily-*.dump.enc" -mmin -2160 -size +0c 2>/dev/null | head -1)" ]] || failures+=("no fresh backup in $d")
done

# The off-server copy (offsite_backup.sh). Silent until it has succeeded once,
# so a server where it was never set up does not alert.
offsite_ok=/var/backups/portfolio/offsite-last-ok
[[ ! -e "${offsite_ok}" || -n "$(find "${offsite_ok}" -mmin -2880)" ]] || failures+=("no off-server backup copy for 48 hours")

# Market-data collectors (ops/host/datamoat-collect.py) touch SOURCE.ok after each
# save. Four days, because the exchange is closed on Thursday and Friday.
while IFS= read -r stale; do
  failures+=("collector $(basename "${stale}" .ok) has saved nothing for 4 days")
done < <(find "${DATAMOAT_STATE_DIR:-/var/lib/vps-datamoat}" -name '*.ok' -mmin +5760 2>/dev/null)

if ((${#failures[@]})); then
  # host_alert.py reads the ALERT_* keys from the env file. This used to curl
  # "${ALERT_WEBHOOK_URL:-}" straight from its own environment, which cron
  # leaves empty, so the hourly check failed silently on the box it guards.
  detail="$(IFS=';'; printf '%s' "${failures[*]}")"
  python3 "${project_dir}/scripts/host_alert.py" --env-file "${env_file}" \
    --compose-file "${project_dir}/docker-compose.prod.yml" host-ops-check "${detail}" || true
  printf '%s\n' "${failures[@]}" >&2
  exit 1
fi
