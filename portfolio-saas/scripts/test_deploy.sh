#!/usr/bin/env bash
# Exercise deploy.sh's ordering, image handling and pruning, and the watchdog's
# deploy lock, against a fake Docker. Nothing here talks to a real daemon.
set -Eeuo pipefail
if ((BASH_VERSINFO[0] < 4)) || ! command -v flock >/dev/null 2>&1; then
  for candidate in /opt/homebrew/bin/bash /usr/local/bin/bash; do
    if ((BASH_VERSINFO[0] < 4)) && [[ -x "${candidate}" ]] && "${candidate}" -c '((BASH_VERSINFO[0] >= 4))' 2>/dev/null && command -v flock >/dev/null 2>&1; then
      exec "${candidate}" "$0" "$@"
    fi
  done
  echo "deploy test requires Bash 4+ and flock" >&2
  [[ "${CI:-}" == "true" || "${REQUIRE_DEPLOY_TEST:-0}" == "1" ]] && exit 1
  exit 0
fi

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
scratch="$(mktemp -d)"
trap 'rm -rf "${scratch}"' EXIT
mkdir -p "${scratch}/bin" "${scratch}/scripts"
cp "${source_dir}/scripts/deploy.sh" "${scratch}/scripts/deploy.sh"
cp "${source_dir}/scripts/watchdog_prices.sh" "${scratch}/scripts/watchdog_prices.sh"
touch "${scratch}/docker-compose.prod.yml"
cat >"${scratch}/env" <<'ENV'
PORTFOLIO_DOMAIN=portfolio.example.com
EMAIL_HOST=smtp.example.com
ARCHIVE_WORKER_ENABLED=1
CODAL_WORKER_ENABLED=1
ENV
chmod 600 "${scratch}/env"
printf 'prev\n' >"${scratch}/release"

cat >"${scratch}/bin/df" <<'SH'
#!/usr/bin/env bash
printf 'Filesystem 1B-blocks Used Available Use%% Mounted on\nmock 40000000000 0 30000000000 0%% /\n'
SH
cat >"${scratch}/bin/stat" <<'SH'
#!/usr/bin/env bash
if [[ "${1:-}" == "-c" && "${2:-}" == "%a" ]]; then
  printf '600\n'
else
  /usr/bin/stat "$@"
fi
SH
cat >"${scratch}/bin/sleep" <<'SH'
#!/usr/bin/env bash
exit 0
SH
# The edge as a browser sees it: every header deploy.sh requires.
cat >"${scratch}/bin/curl" <<'SH'
#!/usr/bin/env bash
if [[ " $* " == *" -fsSI "* ]]; then
  printf 'HTTP/2 200\r\n'
  printf "content-security-policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'\r\n"
  printf 'strict-transport-security: max-age=31536000; includeSubDomains\r\n'
  printf 'x-content-type-options: nosniff\r\n'
  printf 'referrer-policy: same-origin\r\n'
  printf 'cross-origin-opener-policy: same-origin\r\n'
fi
exit 0
SH
cat >"${scratch}/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"${MOCK_DOCKER_LOG}"
if [[ " $* " == *" network inspect vps-edge "* ]]; then exit 0; fi
# Only images listed in MOCK_PRESENT exist locally (app-release preloads them).
if [[ "$1 $2" == "image inspect" ]]; then [[ " ${MOCK_PRESENT:-} " == *" $3 "* ]]; exit; fi
if [[ "$1" == "pull" && -n "${MOCK_PULL_FAIL:-}" && "$2" == *"${MOCK_PULL_FAIL}"* ]]; then exit 1; fi
if [[ " $* " == *" ps -q celery_beat"* ]]; then printf 'beat-cid\n'; exit 0; fi
if [[ " $* " == *" inspect -f {{.State.Running}} "* ]]; then printf 'true\n'; exit 0; fi
if [[ " $* " == *" inspect -f {{.State.StartedAt}} "* ]]; then printf '2026-01-01T00:00:00Z\n'; exit 0; fi
if [[ "$1" == "images" ]]; then
  for tag in cur prev old1 old2 latest '<none>'; do printf '%s:%s\n' "${*: -1}" "${tag}"; done
  exit 0
fi
if [[ " $* " == *" run --rm migrate "* ]]; then [[ "${MOCK_MIGRATE_FAIL:-0}" == "0" ]]; exit; fi
# --- replacing the backend and frontend while the site runs
if [[ " $* " == *" migrate --plan "* ]]; then
  [[ "${MOCK_PLAN:-}" != crash ]] || exit 1
  [[ -n "${MOCK_PLAN:-}" ]] && printf 'Planned operations:\n%s\n    Raw SQL\n' "${MOCK_PLAN}" || printf 'Planned operations:\n  No planned migration operations.\n'
  exit 0
fi
if [[ " $* " == *" config --services "* ]]; then printf 'db\nmigrate\nbackend\nfrontend\n'; exit 0; fi
if [[ " $* " == *" config --hash="* ]]; then printf 'service same\n'; exit 0; fi
if [[ " $* " == *'config-hash'* ]]; then printf '%s\n' "${MOCK_RUNNING_HASH:-same}"; exit 0; fi
if [[ " $* " == *'.State.Health.Status'* ]]; then printf '%s\n' "${MOCK_HEALTH:-healthy}"; exit 0; fi
if [[ "$1 $2 $3" == 'inspect -f {{.Name}}' ]]; then printf '/%s\n' "$4"; exit 0; fi
if [[ "$1 $2 $3" == 'inspect -f {{.Image}}' ]]; then printf 'old-image\n'; exit 0; fi
if [[ "$1" == create ]]; then printf 'old-files\n'; exit 0; fi
# MOCK_STATE lists containers, one per line; "up --no-start" adds one, rm removes it.
if [[ "$1" == rm ]]; then grep -vx -- "${*: -1}" "${MOCK_STATE}" >"${MOCK_STATE}.new"; mv "${MOCK_STATE}.new" "${MOCK_STATE}"; exit 0; fi
if [[ " $* " == *" up --no-start "* ]]; then printf '%s-new\n' "${*: -1}" >>"${MOCK_STATE}"; exit 0; fi
if [[ " $* " == *" ps -q "* || " $* " == *" ps -aq "* ]]; then grep "^${*: -1}-" "${MOCK_STATE}"; exit 0; fi
exit 0
SH
chmod +x "${scratch}/bin/"*

run_deploy() {
  printf '%s\n' db-1 redis-1 broker-1 backend-old frontend-old >"${scratch}/state"
  env MOCK_STATE="${scratch}/state" PATH="${scratch}/bin:${PATH}" PROJECT_DIR="${scratch}" ENV_FILE="${scratch}/env" \
    RELEASE_FILE="${scratch}/release" MOCK_DOCKER_LOG="${scratch}/docker.log" \
    "$@" "${scratch}/scripts/deploy.sh" >"${scratch}/out" 2>"${scratch}/err"
}
fail() { echo "FAIL: $*" >&2; cat "${scratch}/err" "${scratch}/docker.log" >&2; exit 1; }
# Empty when the line is missing, so the caller can say which one.
line_of() { { grep -n -- "$1" "${scratch}/docker.log" || true; } | head -1 | cut -d: -f1; }

# A CI deploy: both images pulled from GHCR, nothing built on the box, the
# workers stopped before migrate and started only after it.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur || fail "CI deploy did not succeed"
grep -qx 'pull ghcr.io/parhambeik/portfolio-backend:cur' "${scratch}/docker.log" || fail "backend not pulled"
grep -qx 'pull ghcr.io/parhambeik/portfolio-frontend:cur' "${scratch}/docker.log" || fail "frontend not pulled"
grep -qx 'tag ghcr.io/parhambeik/portfolio-backend:cur portfolio-saas-backend:latest' "${scratch}/docker.log" || fail "backend not tagged"
grep -qx 'tag ghcr.io/parhambeik/portfolio-frontend:cur portfolio-saas-frontend:latest' "${scratch}/docker.log" || fail "frontend not tagged"
grep -q ' build' "${scratch}/docker.log" && fail "built on the box despite IMAGE_TAG"

# An image app-release already loaded from the run's artifact is not pulled again.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_PRESENT=ghcr.io/parhambeik/portfolio-backend:cur || fail "preloaded deploy did not succeed"
grep -q '^pull ghcr.io/parhambeik/portfolio-backend:cur' "${scratch}/docker.log" && fail "preloaded backend pulled again"
grep -qx 'pull ghcr.io/parhambeik/portfolio-frontend:cur' "${scratch}/docker.log" || fail "frontend not pulled next to a preloaded backend"
grep -qx 'tag ghcr.io/parhambeik/portfolio-backend:cur portfolio-saas-backend:latest' "${scratch}/docker.log" || fail "preloaded backend not tagged"
stop_at="$(line_of ' stop celery_beat')"; migrate_at="$(line_of ' run --rm migrate')"; up_at="$(line_of ' up -d --no-deps --remove-orphans')"
[[ -n "${stop_at}" && -n "${migrate_at}" && -n "${up_at}" ]] || fail "stop, migrate or up missing"
(( stop_at < migrate_at && migrate_at < up_at )) || fail "stop -> migrate -> up out of order"

# Pruning keeps the release now serving and the previous one, removes older
# SHAs, and never reaches for a blanket prune that would hit other stacks.
for repo in backend frontend; do
  for tag in old1 old2; do
    grep -qx "rmi ghcr.io/parhambeik/portfolio-${repo}:${tag}" "${scratch}/docker.log" || fail "${repo}:${tag} not pruned"
  done
  for tag in cur prev latest '<none>'; do
    grep -qx "rmi ghcr.io/parhambeik/portfolio-${repo}:${tag}" "${scratch}/docker.log" && fail "${repo}:${tag} was pruned"
  done
done
(( "$(line_of 'rmi ')" > up_at )) || fail "pruned before the new stack was up"
grep -q 'image prune\|system prune' "${scratch}/docker.log" && fail "blanket prune would touch other stacks"

# Without a database change the old backend and frontend serve until their
# replacements are ready, and nginx is moved over before the old backend stops.
grep -q ' stop .*backend' "${scratch}/docker.log" && fail "backend stopped although the database does not change"
grep -q 'title=The site stays up' "${scratch}/out" || fail "did not say that the site stays up"
start_at="$(line_of '^start backend-new$')"; old_stop_at="$(line_of '^stop -t 35 backend-old$')"
to_old_at="$(line_of 'backend-old:8000')"; to_new_at="$(line_of 'backend-new:8000')"
[[ -n "${start_at}" && -n "${old_stop_at}" && -n "${to_old_at}" && -n "${to_new_at}" ]] || fail "backend was not replaced beside the old one"
(( migrate_at < to_old_at && to_old_at < start_at && start_at < to_new_at && to_new_at < old_stop_at )) || fail "backend replaced out of order"
(( "$(line_of '^start frontend-new$')" < "$(line_of '^stop -t 35 frontend-old$')" )) || fail "old frontend stopped before the new one started"
grep -q ' up -d .* migrate' "${scratch}/docker.log" && fail "migrate would run a second time"
[[ "$(sort "${scratch}/state" | paste -sd ' ' -)" == "backend-new broker-1 db-1 frontend-new redis-1" ]] || fail "old containers left behind"

# A migration, or a changed database container, pauses the site and says why.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_PLAN=portfolio.0099_example || fail "release with a migration did not succeed"
grep -q 'title=This release pauses the site.*portfolio.0099_example' "${scratch}/out" || fail "paused without naming the migration"
(( "$(line_of ' stop celery_beat.* backend$')" < "$(line_of ' run --rm migrate')" )) || fail "old backend still up during a migration"
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_RUNNING_HASH=other || fail "release with a changed database container did not succeed"
grep -q 'title=This release pauses the site.*restarts db' "${scratch}/out" || fail "database restart not announced"

# An image that cannot even list its migrations ends the release untouched.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_PLAN=crash && fail "a broken image was accepted"
grep -q ' stop ' "${scratch}/docker.log" && fail "something was stopped for a broken image"

# A backend that never becomes ready is removed and the old one keeps serving.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_HEALTH=starting && fail "an unready backend was accepted"
grep -q '^stop -t 35' "${scratch}/docker.log" && fail "old backend stopped although the new one was not ready"
grep -qx 'rm -f backend-new' "${scratch}/docker.log" || fail "unready backend left behind"
[[ "$(grep 'nginx -s reload' "${scratch}/docker.log" | tail -1)" == *' backend:8000'* ]] || fail "nginx left pointing at one container"

# A failed migration leaves the new stack unstarted and prunes nothing.
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_MIGRATE_FAIL=1 && fail "failed migration was accepted"
grep -q ' up -d --no-deps --remove-orphans' "${scratch}/docker.log" && fail "new stack started after a failed migration"
grep -q '^rmi ' "${scratch}/docker.log" && fail "pruned after a failed migration"

# MinIO's image is gone from the public registries. A server without it restores
# our GHCR copy, under the name both compose files use, before anything stops.
minio_name='minio/minio:RELEASE.2024-10-13T13-34-11Z'
minio_copy='ghcr.io/parhambeik/portfolio-minio@sha256:477acdac119305949d9a6f5f3fbe2d8029e18c5e39de11034d3ffec03cc69e48'
for file in docker-compose.yml docker-compose.prod.yml; do
  grep -qx "    image: ${minio_name}" "${source_dir}/${file}" || fail "${file} names another MinIO image than deploy.sh restores"
done
: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur || fail "deploy without the MinIO image did not succeed"
grep -qx "tag ${minio_copy} ${minio_name}" "${scratch}/docker.log" || fail "MinIO copy not tagged for compose"
pull_at="$(line_of "^pull ${minio_copy}\$")"; stop_at="$(line_of ' stop celery_beat')"
[[ -n "${pull_at}" ]] && (( pull_at < stop_at )) || fail "MinIO not restored before the stop"

: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_PRESENT="${minio_name}" || fail "deploy with the MinIO image did not succeed"
grep -q 'portfolio-minio' "${scratch}/docker.log" && fail "MinIO fetched although the server has it"

: >"${scratch}/docker.log"
run_deploy IMAGE_TAG=cur MOCK_PULL_FAIL=portfolio-minio && fail "deploy went on without a MinIO image"
grep -q ' stop celery_beat' "${scratch}/docker.log" && fail "stack stopped although MinIO could not be restored"

# A manual deploy with only BACKEND_IMAGE builds just the frontend.
: >"${scratch}/docker.log"
run_deploy BACKEND_IMAGE=ghcr.io/example/portfolio-backend:abc || fail "BACKEND_IMAGE deploy did not succeed"
grep -qx 'pull ghcr.io/example/portfolio-backend:abc' "${scratch}/docker.log" || fail "BACKEND_IMAGE not pulled"
grep -q ' build frontend$' "${scratch}/docker.log" || fail "frontend not built"
grep -q ' build$' "${scratch}/docker.log" && fail "backend rebuilt despite BACKEND_IMAGE"
grep -q '^rmi ' "${scratch}/docker.log" && fail "pruned without IMAGE_TAG"

# The watchdog yields while a deploy holds the env-file lock.
: >"${scratch}/docker.log"
PATH="${scratch}/bin:${PATH}" PROJECT_DIR="${scratch}" ENV_FILE="${scratch}/env" \
  MOCK_DOCKER_LOG="${scratch}/docker.log" flock -x "${scratch}/env" \
  bash "${scratch}/scripts/watchdog_prices.sh" >"${scratch}/out" 2>"${scratch}/err"
grep -q 'deployment in progress' "${scratch}/out" || fail "watchdog did not yield to the deploy lock"
[[ ! -s "${scratch}/docker.log" ]] || fail "watchdog touched Docker during a deploy"

echo "deploy tests passed"
