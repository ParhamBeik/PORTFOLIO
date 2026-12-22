#!/usr/bin/env bash
# Unified 2-tier VPS resource guard (replaces legacy pause-only throttle + disk-watermark scripts).
#   Tier 1 (SOFT):      psi_io avg60 > 65.0 -> cap Tier-3 CPUs to 0.25 (containers stay up; zero ops_check false alarms).
#   Tier 2 (EMERGENCY): MemAvailable < 450 MB OR disk >= 85% OR free < 4 GiB -> docker stop -t 10 Tier-3 (actually frees RAM/disk I/O).
# Recovery requires 3 consecutive green minutes (and mem >= 700 MB, disk <= 82%, free >= 6 GiB when recovering from STOPPED).
set -euo pipefail

STATE_FILE="/run/vps-throttle.state"
ORIG_CPU_FILE="/run/vps-throttle.orig-cpus"
TS_UTC="$(date -u +%FT%TZ)"
TIER3_CONTAINERS=(
  "portfolio-saas-celery_worker_quant-1"
  "bama-ml"
  "portfolio-saas-celery_worker_codal-1"
  "portfolio-saas-celery_worker_archive-1"
)
SOFT_CPUS="0.25"
SOFT_NANO=250000000

mem_avail_mb="$(awk '/MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)"
read -r _total _used disk_avail_kb disk_use_pct _ < <(df -Pk / | awk 'NR==2 {print $2, $3, $4, $5}')
disk_use_pct="${disk_use_pct%%%}"
# Use avg60 ($3) instead of avg10 ($2) so 10-second bursts do not flap the guard.
psi_io="$(awk '/^some/ {split($3,a,"="); printf "%.2f", a[2]}' /proc/pressure/io 2>/dev/null || echo "0.00")"

level="OK"
reason=""
if [ "${mem_avail_mb}" -lt 450 ]; then
  level="EMERGENCY"
  reason="mem_avail_mb=${mem_avail_mb}<450"
elif [ "${disk_use_pct}" -ge 85 ] || [ "${disk_avail_kb}" -lt 4194304 ]; then
  level="EMERGENCY"
  reason="disk_use_pct=${disk_use_pct}%,avail_kb=${disk_avail_kb}"
elif awk -v p="$psi_io" 'BEGIN{exit !(p > 65.0)}'; then
  level="SOFT"
  reason="psi_io_avg60=${psi_io}>65.0"
fi

prev_state="OK"
green_streak=0
if [ -f "${STATE_FILE}" ]; then
  read -r prev_state green_streak < "${STATE_FILE}" || true
fi

# ORIG_CPU_FILE holds "NAME CONTAINER-ID NANOCPUS" for each limited container. The
# id matters: a release replaces the containers, and the new ones start with their
# own limits, so what was saved for the old ones no longer applies.
save_orig_cpu() {
  local cname="$1" id nano
  read -r id nano < <(docker inspect -f '{{.Id}} {{.HostConfig.NanoCpus}}' "${cname}" 2>/dev/null) || return 1
  [ -n "${nano}" ] || return 1
  grep -qs "^${cname} ${id} " "${ORIG_CPU_FILE}" && return 0
  # Already at our own limit but not in the file: left behind by an earlier
  # failed restore. No worker is configured this low, so it means "no limit".
  [ "${nano}" = "${SOFT_NANO}" ] && nano=0
  { grep -sv "^${cname} " "${ORIG_CPU_FILE}" || true; echo "${cname} ${id} ${nano}"; } > "${ORIG_CPU_FILE}.new"
  mv -f "${ORIG_CPU_FILE}.new" "${ORIG_CPU_FILE}"
}

# Put every limit back. One that fails is logged and stays in the file, and the
# next run tries it again.
restore_orig_cpus() {
  local cname id nano now want left=""
  [ -f "${ORIG_CPU_FILE}" ] || return 0
  while read -r cname id nano; do
    [ -n "${nano}" ] || continue
    if ! now="$(docker inspect -f '{{.HostConfig.NanoCpus}}' "${id}" 2>&1)"; then
      # Replaced by a release: nothing to put back. Any other error: try again.
      case "${now}" in *[Nn]"o such "*) continue ;; esac
    fi
    # `docker update --cpus=0` succeeds and changes nothing (Docker treats 0 as
    # "not given"), so "no limit" has to be every core of the machine.
    want="${nano}"
    [ "${want}" -gt 0 ] || want="$(( $(nproc) * 1000000000 ))"
    docker update --cpus="$(awk -v n="${want}" 'BEGIN{printf "%.3f", n/1000000000}')" "${id}" >/dev/null 2>&1 || true
    now="$(docker inspect -f '{{.HostConfig.NanoCpus}}' "${id}" 2>/dev/null || true)"
    if [ "${now}" != "${want}" ]; then
      echo "${TS_UTC} THROTTLE_RESTORE_FAILED target=${cname} nano_cpus=${now:-unknown} wanted=${want}"
      left="${left}${cname} ${id} ${nano}"$'\n'
    fi
  done < "${ORIG_CPU_FILE}"
  if [ -n "${left}" ]; then
    printf '%s' "${left}" > "${ORIG_CPU_FILE}.new"
    mv -f "${ORIG_CPU_FILE}.new" "${ORIG_CPU_FILE}"
  else
    rm -f "${ORIG_CPU_FILE}"
  fi
}

if [ "${level}" = "EMERGENCY" ]; then
  echo "STOPPED 0" > "${STATE_FILE}"
  stopped_any=0
  for cname in "${TIER3_CONTAINERS[@]}"; do
    running="$(docker inspect -f '{{.State.Running}}' "${cname}" 2>/dev/null || echo absent)"
    if [ "${running}" = "true" ]; then
      docker stop -t 10 "${cname}" >/dev/null 2>&1 || true
      echo "${TS_UTC} THROTTLE_STOP target=${cname} reason=${reason}"
      stopped_any=1
    fi
  done
  if [ "${stopped_any}" -eq 0 ] && [ "${prev_state}" != "STOPPED" ]; then
    echo "${TS_UTC} THROTTLE_STOP_ACTIVE reason=${reason}"
  fi
elif [ "${level}" = "SOFT" ]; then
  if [ "${prev_state}" = "STOPPED" ]; then
    echo "STOPPED 0" > "${STATE_FILE}"
    exit 0
  fi
  echo "SOFT 0" > "${STATE_FILE}"
  for cname in "${TIER3_CONTAINERS[@]}"; do
    running="$(docker inspect -f '{{.State.Running}}' "${cname}" 2>/dev/null || echo absent)"
    # Never limit a container whose own value could not be saved first.
    if [ "${running}" = "true" ] && save_orig_cpu "${cname}"; then
      docker update --cpus="${SOFT_CPUS}" "${cname}" >/dev/null 2>&1 || true
    fi
  done
  if [ "${prev_state}" != "SOFT" ]; then
    echo "${TS_UTC} THROTTLE_SOFT cpus=${SOFT_CPUS} reason=${reason}"
  fi
else
  if [ "${prev_state}" != "OK" ]; then
    if [ "${prev_state}" = "STOPPED" ] && { [ "${mem_avail_mb}" -lt 700 ] || [ "${disk_use_pct}" -gt 82 ] || [ "${disk_avail_kb}" -lt 6291456 ]; }; then
      echo "STOPPED 0" > "${STATE_FILE}"
      exit 0
    fi
    green_streak=$((green_streak + 1))
    if [ "${green_streak}" -ge 3 ]; then
      echo "OK 0" > "${STATE_FILE}"
      for cname in "${TIER3_CONTAINERS[@]}"; do
        docker unpause "${cname}" >/dev/null 2>&1 || true
        running="$(docker inspect -f '{{.State.Running}}' "${cname}" 2>/dev/null || echo absent)"
        if [ "${running}" = "false" ]; then
          docker start "${cname}" >/dev/null 2>&1 || true
          echo "${TS_UTC} THROTTLE_START target=${cname} mem_avail_mb=${mem_avail_mb} disk_use_pct=${disk_use_pct}"
        fi
      done
      restore_orig_cpus
      echo "${TS_UTC} THROTTLE_CLEAR mem_avail_mb=${mem_avail_mb} disk_use_pct=${disk_use_pct}"
    else
      echo "${prev_state} ${green_streak}" > "${STATE_FILE}"
    fi
  else
    echo "OK 0" > "${STATE_FILE}"
    restore_orig_cpus # only finds work after a failed restore
  fi
fi
