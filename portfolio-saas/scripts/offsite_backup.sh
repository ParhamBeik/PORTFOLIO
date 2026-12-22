#!/usr/bin/env bash
# Copy the newest encrypted database dump to storage outside this server, read
# the copy back, compare checksums, then drop the oldest copies.
# Setup, destinations and restore steps: docs/BACKUP-RUNBOOK.md
#
# Required:
#   OFFSITE_DEST        <rclone remote>:<bucket or folder>, e.g. offsite:my-bucket/portfolio
#                       The remote itself comes from RCLONE_CONFIG_<REMOTE>_* variables.
# Optional:
#   BACKUP_DIR          default /var/backups/portfolio
#   OFFSITE_KEEP        copies to keep, default 7
#   OFFSITE_MAX_AGE_HOURS  refuse a newest dump older than this, default 36
#   BACKUP_PASSPHRASE_FILE  needed only if the newest dump is not encrypted yet
#   RCLONE_BWLIMIT      rclone's own speed limit, e.g. 4M
#
# Exits non-zero on any failure. Never prints credentials, and never prints
# OFFSITE_DEST beyond the remote's name.
set -Eeuo pipefail

fail() { echo "offsite backup FAILED: $*" >&2; exit 1; }

dest="${OFFSITE_DEST:-}"
backup_dir="${BACKUP_DIR:-/var/backups/portfolio}"
keep="${OFFSITE_KEEP:-7}"
max_age_hours="${OFFSITE_MAX_AGE_HOURS:-36}"

[[ -n "${dest}" ]] || fail "OFFSITE_DEST is not set; refusing to run without a destination"
# A bare path would "succeed" by copying onto the same disk. An rclone
# connection string (":s3,secret_access_key=...:") would put a key in `ps`.
[[ "${dest}" =~ ^[A-Za-z0-9_]+:[A-Za-z0-9._/-]+$ ]] || fail "OFFSITE_DEST must look like remote:bucket/folder"
dest="${dest%/}"
[[ "${keep}" =~ ^[1-9][0-9]*$ ]] || fail "OFFSITE_KEEP must be a whole number of 1 or more"
[[ "${max_age_hours}" =~ ^[1-9][0-9]*$ ]] || fail "OFFSITE_MAX_AGE_HOURS must be a whole number of 1 or more"
for tool in rclone openssl sha256sum flock; do
  command -v "${tool}" >/dev/null || fail "${tool} is not installed"
done

# Our own lock, never the nightly dump's: that script skips its run when its
# lock is held, so sharing it could silently cost a night's backup.
exec 9>"${backup_dir}/.offsite.lock"
flock -n 9 || fail "another offsite copy is still running"

work="$(mktemp -d "${backup_dir}/.offsite.XXXXXX")"
trap 'rm -rf "${work}"' EXIT

# Names carry the date, so the last one in name order is the newest.
newest="$(find "${backup_dir}" -maxdepth 1 -type f \
  \( -name 'daily-????-??-??.dump.enc' -o -name 'daily-????-??-??.dump' \) | sort | tail -1)"
[[ -n "${newest}" ]] || fail "no dump found in ${backup_dir}"
[[ -s "${newest}" ]] || fail "$(basename "${newest}") is empty"
[[ -n "$(find "${newest}" -mmin "-$((max_age_hours * 60))")" ]] \
  || fail "$(basename "${newest}") is older than ${max_age_hours} hours; is the nightly dump running?"

if [[ "${newest}" == *.enc ]]; then
  # The nightly job already encrypts. Prove it: a plain dump under an .enc name
  # must never leave the server.
  [[ "$(head -c 8 "${newest}" | tr -d '\0')" == "Salted__" ]] \
    || fail "$(basename "${newest}") is not openssl-encrypted; refusing to send it"
  [[ -s "${newest}.sha256" ]] || fail "$(basename "${newest}") has no .sha256 file, so the nightly job never verified it"
  source_file="${newest}"
  want="$(awk 'NR==1 {print $1}' "${newest}.sha256")"
  [[ "$(sha256sum "${source_file}" | awk '{print $1}')" == "${want}" ]] \
    || fail "$(basename "${newest}") does not match its own checksum; the local dump is damaged"
else
  [[ -r "${BACKUP_PASSPHRASE_FILE:-}" ]] || fail "the dump is not encrypted and BACKUP_PASSPHRASE_FILE is missing or unreadable"
  source_file="${work}/$(basename "${newest}").enc"
  # Same settings as the nightly job, so one restore command opens both.
  openssl enc -aes-256-cbc -salt -pbkdf2 -iter 310000 \
    -pass "file:${BACKUP_PASSPHRASE_FILE}" -in "${newest}" -out "${source_file}" || fail "encryption failed"
  want="$(sha256sum "${source_file}" | awk '{print $1}')"
fi

name="$(basename "${source_file}")"
remote="${dest}/${name}"
echo "Copying ${name} ($(stat -c %s "${source_file}") bytes) to remote '${dest%%:*}'"
rclone copyto --retries 3 "${source_file}" "${remote}" || fail "upload failed"

# Read every byte back. A provider's stored hash only says what it received.
got="$(rclone cat "${remote}" | sha256sum | awk '{print $1}')" || fail "could not read the copy back"
if [[ "${got}" != "${want}" ]]; then
  rclone deletefile "${remote}" || true
  rclone deletefile "${remote}.sha256" 2>/dev/null || true
  fail "the copy's checksum differs from the original; the bad copy was removed and older copies were kept"
fi
printf '%s  %s\n' "${want}" "${name}" >"${work}/sum"
rclone copyto "${work}/sum" "${remote}.sha256" || fail "could not store the checksum file"

# Only now, with a verified new copy in place, drop the oldest ones. Anything
# not named like a daily dump is left alone.
listing="$(rclone lsf --files-only "${dest}")" || fail "could not list the copies"
mapfile -t copies < <(grep -E '^daily-[0-9]{4}-[0-9]{2}-[0-9]{2}\.dump\.enc$' <<<"${listing}" | sort -r)
[[ " ${copies[*]} " == *" ${name} "* ]] || fail "the new copy is missing from the listing"
for old in "${copies[@]:keep}"; do
  rclone deletefile "${dest}/${old}" || fail "could not delete old copy ${old}"
  rclone deletefile "${dest}/${old}.sha256" || echo "note: ${old} had no checksum file" >&2
  echo "Removed old copy ${old}"
done

# ops_check.sh alerts when this file goes stale.
date -u +%FT%TZ >"${backup_dir}/offsite-last-ok"
echo "offsite backup OK: ${name} sha256=${want:0:16}... copies=$(( ${#copies[@]} < keep ? ${#copies[@]} : keep ))"
