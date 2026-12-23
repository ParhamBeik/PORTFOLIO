#!/usr/bin/env bash
# Run fork_probe.py inside the backend that test_release_gap.sh leaves running:
# the real image, with production's settings, database and Redis.
# For GitHub (release-test.yml) only.
set -Eeuo pipefail
[[ "${CI:-}" == "true" ]] || { echo "only for a throwaway CI machine" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
backend="$(docker ps -q --filter label=com.docker.compose.project=portfolio-saas --filter label=com.docker.compose.service=backend)"
docker cp -q "${here}/fork_probe.py" "${backend}:/tmp/fork_probe.py"
# Sentry is on in production and can start threads; this address answers nothing.
docker exec -e PYTHONPATH=/app -e DJANGO_SETTINGS_MODULE=config.settings \
  -e SENTRY_DSN=http://key@127.0.0.1:9/1 -e ANALYTICS_THROTTLE=100000/min \
  -e ANALYTICS_MAX_CONCURRENT_PER_USER=100 -e ANALYTICS_MAX_CONCURRENT_GLOBAL=100 \
  "${backend}" python /tmp/fork_probe.py check | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
