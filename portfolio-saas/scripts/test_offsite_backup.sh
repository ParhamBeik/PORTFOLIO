#!/usr/bin/env bash
# Exercise offsite_backup.sh against real rclone and a folder standing in for
# the remote. No network, no database, no real data. Needs Linux, rclone, flock.
set -Eeuo pipefail

script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/offsite_backup.sh"
scratch="$(mktemp -d)"
trap 'rm -rf "${scratch}"' EXIT
backups="${scratch}/backups"; remote="${scratch}/remote"; passfile="${scratch}/pass"
mkdir -p "${backups}" "${remote}" "${scratch}/bin"
echo "synthetic-passphrase-$RANDOM" >"${passfile}"
today="$(date -u +%F)"

fail() { echo "FAIL: $*" >&2; cat "${scratch}/out" >&2; exit 1; }
run() {
  env RCLONE_CONFIG_T_TYPE=local RCLONE_CONFIG_T_SECRET_ACCESS_KEY=canary-secret BACKUP_DIR="${backups}" \
    OFFSITE_DEST="T:${remote}" "$@" bash "${script}" >"${scratch}/out" 2>&1
}
refuses() { # <text expected in the error> <env...>
  local expect="$1"; shift
  if run "$@"; then fail "accepted: ${expect}"; fi
  grep -q -- "${expect}" "${scratch}/out" || fail "wrong error, expected: ${expect}"
}
make_dump() { # an encrypted dump and checksum, as the nightly job writes them
  local file="${backups}/daily-$1.dump.enc"
  head -c 300000 /dev/urandom | openssl enc -aes-256-cbc -salt -pbkdf2 -iter 310000 -pass "file:${passfile}" -out "${file}"
  sha256sum "${file}" >"${file}.sha256"
}

# No destination, a path on this same disk, or a key inside the destination.
refuses "OFFSITE_DEST is not set" OFFSITE_DEST=
refuses "must look like remote:bucket" OFFSITE_DEST=/var/backups/copy
refuses "must look like remote:bucket" "OFFSITE_DEST=:s3,secret_access_key=canary-secret:b"
grep -q canary-secret "${scratch}/out" && fail "printed a secret from OFFSITE_DEST"
refuses "no dump found"

# A good run: identical bytes, a usable checksum file, the success marker.
make_dump "${today}"
run || fail "a good dump was not copied"
cmp "${backups}/daily-${today}.dump.enc" "${remote}/daily-${today}.dump.enc" || fail "copy differs"
(cd "${remote}" && sha256sum -c --quiet "daily-${today}.dump.enc.sha256") || fail "stored checksum is wrong"
[[ -s "${backups}/offsite-last-ok" ]] || fail "no success marker"
grep -q canary-secret "${scratch}/out" && fail "printed a secret"
run || fail "a second run on the same day failed"

# Keeps the newest N, and never deletes a file it did not name.
for day in 2020-01-01 2020-01-02 2020-01-03; do echo old >"${remote}/daily-${day}.dump.enc"; echo x >"${remote}/daily-${day}.dump.enc.sha256"; done
echo mine >"${remote}/family-photos.zip"
run OFFSITE_KEEP=2 || fail "run with OFFSITE_KEEP=2 failed"
kept="$(cd "${remote}" && ls)"
[[ "${kept}" == "$(printf '%s\n' daily-2020-01-03.dump.enc{,.sha256} "daily-${today}.dump.enc"{,.sha256} family-photos.zip)" ]] || fail "kept the wrong files: ${kept}"
refuses "OFFSITE_KEEP must be" OFFSITE_KEEP=0

# The remote damages the upload: error out, remove the bad copy, keep old ones.
rm "${remote}/daily-${today}.dump.enc"* "${backups}/offsite-last-ok"
real_rclone="$(command -v rclone)"
cat >"${scratch}/bin/rclone" <<SH
#!/usr/bin/env bash
"${real_rclone}" "\$@" || exit
if [[ "\$1" == copyto ]]; then printf X >>"${remote}/daily-${today}.dump.enc"; fi
SH
chmod +x "${scratch}/bin/rclone"
refuses "checksum differs" PATH="${scratch}/bin:${PATH}" OFFSITE_KEEP=1
[[ ! -e "${remote}/daily-${today}.dump.enc" ]] || fail "left a damaged copy behind"
[[ -e "${remote}/daily-2020-01-03.dump.enc" ]] || fail "deleted an old copy after a failed run"
[[ ! -e "${backups}/offsite-last-ok" ]] || fail "marked a failed run as good"

# The upload itself fails.
printf '#!/usr/bin/env bash\nexit 1\n' >"${scratch}/bin/rclone"
refuses "upload failed" PATH="${scratch}/bin:${PATH}"

# Unreachable storage: rclone's own error text must not carry the key either.
refuses "upload failed" RCLONE_CONFIG_T_TYPE=s3 RCLONE_CONFIG_T_PROVIDER=Other RCLONE_CONFIG_T_ACCESS_KEY_ID=canary-id \
  RCLONE_CONFIG_T_ENDPOINT=http://127.0.0.1:1 RCLONE_LOW_LEVEL_RETRIES=1 OFFSITE_DEST=T:bucket/portfolio
grep -q canary- "${scratch}/out" && fail "printed a credential after a failed upload"

# Local problems: damaged, unverified, not really encrypted, or stale.
printf X >>"${backups}/daily-${today}.dump.enc"
refuses "does not match its own checksum"
rm "${backups}/daily-${today}.dump.enc.sha256"
refuses "has no .sha256 file"
echo "PGDMP plain" >"${backups}/daily-${today}.dump.enc"
refuses "not openssl-encrypted"
make_dump "${today}"; touch -d '3 days ago' "${backups}/daily-${today}.dump.enc"
refuses "older than 36 hours"

# A plain dump is encrypted first, and never leaves without a passphrase.
rm "${backups}"/daily-*
echo "PGDMP plain" >"${backups}/daily-${today}.dump"
refuses "BACKUP_PASSPHRASE_FILE is missing"
run BACKUP_PASSPHRASE_FILE="${passfile}" || fail "plain dump was not encrypted and copied"
grep -q PGDMP "${remote}/daily-${today}.dump.enc" && fail "sent a readable dump"
[[ "$(openssl enc -d -aes-256-cbc -pbkdf2 -iter 310000 -pass "file:${passfile}" -in "${remote}/daily-${today}.dump.enc")" == "PGDMP plain" ]] \
  || fail "the copy does not decrypt with the runbook command"
[[ -z "$(find "${backups}" -name '.offsite.??????')" ]] || fail "left temporary files behind"

echo "offsite backup tests passed"
