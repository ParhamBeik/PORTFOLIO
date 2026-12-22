#!/usr/bin/env bash
# Does the server run what git says? Read-only on both sides.
#   check_drift.sh           one line per file in files.txt
#   check_drift.sh --diff    also print the differences (- git, + server)
# Exit 0 = everything matches, 1 = something differs, 2 = could not check.
# The differences are printed only on request: somebody may have pasted a
# password into the server's copy, and this output ends up in chats and CI logs.
# DRIFT_SSH overrides the ssh command (tests use a local shell).
set -Eeuo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
read -r -a remote <<<"${DRIFT_SSH:-ssh vps}"
show_diff=0
[[ "${1:-}" != "--diff" ]] || show_diff=1
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

list="$(grep -vE '^[[:space:]]*(#|$)' "${here}/files.txt")"

# One connection for every file: each comes back as "NAME MODE BASE64".
# shellcheck disable=SC2016
script='while read -r name path mode; do
  if [ "$path" = crontab:root ]; then body="$(crontab -l | base64 | tr -d "\n")"; have=-
  elif [ -f "$path" ]; then body="$(base64 < "$path" | tr -d "\n")"; have="$(stat -c %a "$path")"
  else body=; have=missing; fi
  echo "$name $have $body"
done; echo END'
"${remote[@]}" "${script}" <<<"${list}" >"${tmp}/answer" || { echo "cannot read the server" >&2; exit 2; }
[[ "$(tail -n 1 "${tmp}/answer")" == END ]] || { echo "the server's answer was cut short" >&2; exit 2; }

drift=0
while read -r name path mode; do
  read -r _ have body < <(grep "^${name} " "${tmp}/answer")
  if [[ "${have}" == missing ]]; then
    echo "MISSING  ${path}"; drift=1; continue
  fi
  base64 -d <<<"${body}" >"${tmp}/server"
  if ! cmp -s "${here}/${name}" "${tmp}/server"; then
    echo "DIFFERS  ${path}"; drift=1
    ((show_diff == 0)) || diff -u --label "git/${name}" --label "server:${path}" "${here}/${name}" "${tmp}/server" || true
  elif [[ "${have}" != "${mode}" ]]; then
    echo "MODE     ${path} is ${have}, git says ${mode}"; drift=1
  else
    echo "same     ${path}"
  fi
done <<<"${list}"
exit "${drift}"
