#!/usr/bin/env bash
# Run real releases with deploy.sh on a throwaway machine while pretend visitors
# keep asking, and count what they noticed. For GitHub (release-test.yml) only:
# it builds images, starts the whole production stack and edits /etc/hosts.
#
# Expects images built beforehand: test-backend:a and test-frontend:a.
set -Eeuo pipefail
[[ "${CI:-}" == "true" ]] || { echo "only for a throwaway CI machine" >&2; exit 1; }

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"
domain=portfolio.test
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
problems=()

# --- images: b = an ordinary release, m = one with a migration, x = one that cannot start
overlay() { docker build -q -t "$1" - >/dev/null; }
# The visitors ask far more often than one person may, so lift the rate limits.
overlay test-backend:a <<'D'
FROM test-backend:a
ENV ANON_THROTTLE=100000/min USER_THROTTLE=100000/min LOGIN_THROTTLE=100000/min
D
overlay test-backend:b <<'D'
FROM test-backend:a
RUN echo b >/app/RELEASE
D
leaf="$(basename "$(find "${source_dir}/backend/perf/migrations" -name '0*.py' | sort | tail -1)" .py)"
overlay test-backend:m <<D
FROM test-backend:b
RUN printf 'from django.db import migrations\n\n\nclass Migration(migrations.Migration):\n    dependencies = [("perf", "${leaf}")]\n    operations = [migrations.RunSQL("SELECT 1", "SELECT 1")]\n' >/app/perf/migrations/9999_release_test.py
D
overlay test-backend:x <<'D'
FROM test-backend:b
RUN echo 'raise RuntimeError("release test: this version cannot start")' >/app/config/asgi.py
D
# A new site build names its files anew, so an old page and a new server disagree.
overlay test-frontend:b <<'D'
FROM test-frontend:a
RUN cd /usr/share/nginx/html && old="$(sed -n 's|.*src="/assets/\([^"]*\)\.js".*|\1|p' index.html)" \
 && mv "assets/${old}.js" "assets/${old}-b.js" && sed -i "s|/assets/${old}\.js|/assets/${old}-b.js|" index.html
D
# MinIO's image is private and plays no part here.
overlay minio/minio:RELEASE.2024-10-13T13-34-11Z <<'D'
FROM alpine:3
RUN printf '#!/bin/sh\nexit 0\n' >/usr/local/bin/mc && chmod +x /usr/local/bin/mc
ENTRYPOINT ["sh", "-c", "exec sleep infinity"]
D

# --- the project, as the server has it
cp -R "${source_dir}/docker-compose.prod.yml" "${source_dir}/scripts" "${source_dir}/deploy" "${work}/"
mkdir -p "${work}/backend" "${work}/frontend"
sed -e "s/portfolio\.example\.com/${domain}/g" \
    -e 's/^EMAIL_HOST=.*/EMAIL_HOST=localhost/' \
    -e 's/^\(ARCHIVE_WORKER_ENABLED\|CODAL_WORKER_ENABLED\|CODAL_DISCOVERY_ENABLED\)=.*/\1=0/' \
    -e "s/^DJANGO_SECRET_KEY=.*/DJANGO_SECRET_KEY=$(openssl rand -hex 40)/" \
    -e '/^GAPGPT_CONFIG_HOST_FILE=/d' -e '/^\(BRS_API_KEY\|TSETMC_API_KEY\)=/d' \
    "${source_dir}/.env.production.example" >"${work}/.env.production"
cat >>"${work}/.env.production" <<'E2'
CODAL_ENABLED=0
CODAL_S3_ACCESS_KEY=synthetic
CODAL_S3_SECRET_KEY=synthetic-only
TSETMC_DIRECT_ENABLED=0
PRICE_STALE_THRESHOLD_SECONDS=86400
E2
chmod 600 "${work}/.env.production"
compose=(docker compose -p portfolio-saas -f "${work}/docker-compose.prod.yml" --env-file "${work}/.env.production")
export COMPOSE_PROJECT_NAME=portfolio-saas

# --- the server's Caddy: same image and same proxy lines as /opt/apps/vps-edge
docker network create vps-edge >/dev/null
cat >"${work}/Caddyfile" <<D
https://${domain} {
	tls internal
	encode gzip zstd
	header {
		Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'"
		Referrer-Policy "strict-origin-when-cross-origin"
		X-Content-Type-Options "nosniff"
		-Server
	}
	reverse_proxy portfolio-frontend:80 {
		flush_interval -1
	}
}
D
docker run -d --name edge --network vps-edge -p 443:443 -v "${work}/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2-alpine >/dev/null
echo "127.0.0.1 ${domain}" | sudo tee -a /etc/hosts >/dev/null
for _ in $(seq 30); do
  docker exec edge cat /data/caddy/pki/authorities/local/root.crt 2>/dev/null >"${work}/ca.crt" && break; sleep 1
done
sudo cp "${work}/ca.crt" /usr/local/share/ca-certificates/release-test.crt
sudo update-ca-certificates >/dev/null

# release <backend version> <frontend version>, the way app-release calls it
release() {
  docker tag "test-backend:$1" "ghcr.io/parhambeik/portfolio-backend:$1$2"
  docker tag "test-frontend:$2" "ghcr.io/parhambeik/portfolio-frontend:$1$2"
  IMAGE_TAG="$1$2" RELEASE_FILE="${work}/.release" PROJECT_DIR="${work}" bash "${work}/scripts/deploy.sh" || return 1
  echo "$1$2" >"${work}/.release"
}

name_of() { docker inspect -f '{{.Name}}' "$1" | tr -d /; }
# Failed requests, proxy errors, nginx reloads and backend worker exits, by time.
timeline() {
  echo "::group::What happened when (UTC): $1"
  /usr/bin/python3 - "${work}/logs" "${work}/probe.json" <<'P' | sort >"${work}/timeline"
import json, pathlib, re, sys
for visitor in json.load(open(sys.argv[2])).values():
    for failure in visitor["failed_at"]:
        print(failure[:12], "VISITOR", failure[16:])
wanted = re.compile(r"\[(?:error|crit|alert|emerg)\]|SIGHUP|Maximum request limit|Finished server process|Booting worker")
for log in pathlib.Path(sys.argv[1]).iterdir():
    for line in log.read_text(errors="replace").splitlines():
        when, _, text = line.partition(" ")
        if log.name == "edge":
            try:
                entry = json.loads(text)
            except ValueError:
                continue
            if entry.get("level") != "error":
                continue
            request = entry.get("request", {})
            text = f"{request.get('method')} {request.get('uri')} {entry.get('status')} {entry.get('msg')}"
        elif not wanted.search(text):
            continue
        print(when[11:23], log.name, text)
P
  head -300 "${work}/timeline"
  echo "::endgroup::"
}

# watch <title> <quiet|pause> <backend> <frontend> [expected exit, default 0]
watch() {
  local title="$1" kind="$2" want="${5:-0}" rc=0 log="${work}/release.log" probe bad followers=() id
  echo "::group::${title}"
  # The release removes these containers, and their logs with them.
  rm -rf "${work}/logs"; mkdir "${work}/logs"
  for id in $("${compose[@]}" ps -q backend frontend) edge; do
    docker logs -t -f --tail 0 "${id}" >"${work}/logs/$(name_of "${id}")" 2>&1 &
    followers+=("$!")
  done
  /usr/bin/python3 "${source_dir}/scripts/release_probe.py" "https://${domain}" "${work}/probe.json" &
  probe=$!
  sleep 3
  release "$3" "$4" >"${log}" 2>&1 || rc=$?
  sleep 3
  kill "${probe}"; wait "${probe}" || true
  kill "${followers[@]}" 2>/dev/null || true
  for id in $("${compose[@]}" ps -q backend frontend); do
    [[ -e "${work}/logs/$(name_of "${id}")" ]] || docker logs -t "${id}" >"${work}/logs/$(name_of "${id}")" 2>&1
  done
  cat "${log}"
  echo "::endgroup::"
  timeline "${title}"
  /usr/bin/python3 - "${title}" "${work}/probe.json" <<'P' | tee -a "${summary}"
import json, sys
print(f"\n**{sys.argv[1]}**\n\n| Visitor | Requests | Failed | Longest time without an answer | Slowest answer |\n| --- | --- | --- | --- | --- |")
for name, r in json.load(open(sys.argv[2])).items():
    print(f"| {name} | {r['requests']} | {r['failed']} {r['failures'] or ''} | {r['longest_silence_s']} s | {r['slowest_answer_s']} s |")
P
  [[ "${rc}" == "${want}" ]] || problems+=("${title}: deploy.sh ended with ${rc}, expected ${want}")
  if [[ "${kind}" == quiet ]]; then
    bad="$(jq -r '[.[] | select(.failed > 0 or .longest_silence_s > 3)] | length' "${work}/probe.json")"
    [[ "${bad}" == 0 ]] || problems+=("${title}: visitors noticed it")
    grep -q 'title=This release pauses' "${log}" && problems+=("${title}: announced a pause")
  else
    grep -q 'title=This release pauses' "${log}" || problems+=("${title}: paused without saying so")
  fi
  # Exactly one container each, and the one the release was meant to leave.
  [[ "$("${compose[@]}" ps -q backend | wc -l)/$("${compose[@]}" ps -q frontend | wc -l)" == 1/1 ]] \
    || problems+=("${title}: not exactly one backend and one frontend left")
}
serving() {
  local image; image="$(docker inspect -f '{{.Image}}' "$("${compose[@]}" ps -q "$1")")"
  [[ "${image}" == "$(docker image inspect -f '{{.Id}}' "test-$1:$2")" ]] || problems+=("$3: $1 is not version $2")
}

echo "::group::First release, on an empty server"
docker tag test-backend:a portfolio-saas-backend:latest
docker tag test-frontend:a portfolio-saas-frontend:latest
"${compose[@]}" up -d --wait db redis broker
"${compose[@]}" run --rm -T --no-deps migrate sh -c 'python manage.py migrate --noinput -v 0 && python manage.py seed_assets && python manage.py shell -c "
from portfolio.models import Asset, Price
Price.objects.create(asset=Asset.objects.first(), price_iranian=1)"'
release a a
echo "::endgroup::"

watch "Ordinary release" quiet b b
serving backend b "Ordinary release"; serving frontend b "Ordinary release"
watch "Release that cannot start" quiet x b 1
serving backend b "Release that cannot start"
watch "Roll back" quiet a a
serving backend a "Roll back"; serving frontend a "Roll back"
watch "Release with a database change" pause m a
serving backend m "Release with a database change"

if ((${#problems[@]})); then
  printf '::error::%s\n' "${problems[@]}"
  exit 1
fi
echo "release test passed"
