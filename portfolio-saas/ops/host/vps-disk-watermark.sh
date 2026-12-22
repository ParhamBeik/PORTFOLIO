#!/usr/bin/env bash
# Pause non-critical writers when free disk is too low to protect Redis BGSAVE.
# Uses docker pause/unpause so containers are never removed by prune.
set -Eeuo pipefail

LOG="${LOG:-/var/log/vps-disk-watermark.log}"
STATE="${STATE:-/var/run/vps-disk-watermark.state}"
MIN_AVAIL_KB="${MIN_AVAIL_KB:-4194304}"
MAX_USE_PCT=83
RESUME_AVAIL_KB="${RESUME_AVAIL_KB:-6291456}"
RESUME_USE_PCT=80

WRITERS=(
  portfolio-saas-celery_worker_archive-1
  portfolio-saas-celery_worker_codal-1
  bama-worker
)

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log() { echo "$(ts) $*" | tee -a "$LOG"; }

read -r _size _used avail_kb use_pct _ < <(df -Pk / | awk "NR==2 {print \$2, \$3, \$4, \$5}")
use_pct="${use_pct%%%}"
paused=0
[[ -f "$STATE" ]] && paused=1

should_pause=0
if (( avail_kb < MIN_AVAIL_KB )) || (( use_pct >= MAX_USE_PCT )); then
  should_pause=1
fi
should_resume=0
if (( paused == 1 )) && (( avail_kb >= RESUME_AVAIL_KB )) && (( use_pct <= RESUME_USE_PCT )); then
  should_resume=1
fi

pause_writers() {
  log "PAUSE disk avail_kb=${avail_kb} use=${use_pct}% — pausing non-critical writers"
  for c in "${WRITERS[@]}"; do
    docker pause "$c" 2>/dev/null || true
  done
  echo "paused $(ts) avail_kb=${avail_kb} use=${use_pct}" > "$STATE"
}

resume_writers() {
  log "RESUME disk avail_kb=${avail_kb} use=${use_pct}% — unpausing non-critical writers"
  for c in "${WRITERS[@]}"; do
    docker unpause "$c" 2>/dev/null || docker start "$c" 2>/dev/null || true
  done
  rm -f "$STATE"
}

if (( should_pause == 1 && paused == 0 )); then
  pause_writers
elif (( should_resume == 1 )); then
  resume_writers
else
  log "ok avail_kb=${avail_kb} use=${use_pct}% paused=${paused}"
fi
