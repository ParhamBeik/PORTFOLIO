set -Eeuo pipefail
here="$PWD/.github/tmp"; root="$PWD/portfolio-saas"; work="$(mktemp -d)"
docker network create vps-edge >/dev/null
docker build -q -t minio/minio:RELEASE.2024-10-13T13-34-11Z - >/dev/null <<'D'
FROM alpine:3
RUN printf '#!/bin/sh\nexit 0\n' >/usr/local/bin/mc && chmod +x /usr/local/bin/mc
ENTRYPOINT ["sh", "-c", "exec sleep infinity"]
D
cp -R "$root/docker-compose.prod.yml" "$root/deploy" "$work/"; mkdir -p "$work/backend" "$work/frontend"
sed -e "s/portfolio\.example\.com/portfolio.test/g" -e 's/^EMAIL_HOST=.*/EMAIL_HOST=localhost/' \
  -e "s/^DJANGO_SECRET_KEY=.*/DJANGO_SECRET_KEY=$(openssl rand -hex 40)/" -e '/^GAPGPT_CONFIG_HOST_FILE=/d' \
  -e '/^\(BRS_API_KEY\|TSETMC_API_KEY\)=/d' "$root/.env.production.example" >"$work/env"
printf 'CODAL_S3_ACCESS_KEY=synthetic\nCODAL_S3_SECRET_KEY=synthetic-only\nTSETMC_DIRECT_ENABLED=0\n' >>"$work/env"
svcs="backend celery_worker_live celery_worker_archive celery_worker_codal celery_worker_quant celery_beat"
override() { # $1 = extra environment line
  echo "services:"; for s in $svcs; do printf '  %s:\n    environment:\n      ANON_THROTTLE: 100000/min\n      USER_THROTTLE: 100000/min\n      ANALYTICS_THROTTLE: 100000/min\n      ANALYTICS_MAX_CONCURRENT_PER_USER: "100"\n      ANALYTICS_MAX_CONCURRENT_GLOBAL: "100"\n%s' "$s" "$1"; done
  printf 'networks:\n  default:\n    internal: true\n'   # nothing here may call the real price sources
}
mem() {
  echo "## $1"; total=0
  for s in $svcs; do
    id="$("${dc[@]}" ps -q "$s")"; f="/sys/fs/cgroup/system.slice/docker-$id.scope/memory.stat"
    mb=$(( $(sudo awk '$1=="anon"{print $2}' "$f") / 1048576 )); total=$((total+mb)); printf '%s=%s ' "${s#celery_worker_}" "$mb"
  done; echo "total=$total"
}
for v in "$@"; do
  echo "################ $v"
  override "$([ $v = arena ] && printf '      MALLOC_ARENA_MAX: "2"\n ' || true)" >"$work/o.yml"
  docker tag "img:$v" portfolio-saas-backend:latest
  dc=(docker compose -p m -f "$work/docker-compose.prod.yml" -f "$work/o.yml" --env-file "$work/env")
  "${dc[@]}" up -d --wait db redis broker minio >/dev/null 2>&1
  "${dc[@]}" run --rm -T --no-deps -e DJANGO_DEBUG=1 -e ENVIRONMENT=dev -v "$here:/t:ro" migrate sh -c \
    "python manage.py migrate --noinput -v 0 && python manage.py seed_assets >/dev/null && python manage.py seed_demo && python manage.py shell -c 'exec(open(\"/t/seed.py\").read())'" 2>&1 | tail -3
  "${dc[@]}" up -d --wait $svcs >"$work/up.log" 2>&1 || { tail -20 "$work/up.log"; "${dc[@]}" logs --tail 30 backend celery_beat; }
  sleep 60; mem "idle, a minute after start"
  docker cp "$here/load.py" "$("${dc[@]}" ps -q backend):/tmp/load.py" >/dev/null
  "${dc[@]}" exec -T backend python /tmp/load.py
  mem "after 210 page requests"
  "${dc[@]}" exec -T backend python -c "
from config import celery_app as a
for t in ('portfolio.tasks.run_best_overall_snapshots','portfolio.tasks.sweep_my_optimal_snapshots'): a.send_task(t)
for q in ('archive','codal','quant'):
    for i in range(60): a.send_task('celery.ping', queue=q)"
  sleep 60; mem "a minute after the four-hourly optimizer jobs"
  echo "restarts: $(docker inspect -f '{{.RestartCount}}' $("${dc[@]}" ps -q $svcs) | paste -sd' ')"
  "${dc[@]}" logs celery_worker_live 2>&1 | grep -oE "(run_best_overall|sweep_my_optimal)[a-z_]*.{0,80}" | head -3 || true
  "${dc[@]}" down -v >/dev/null 2>&1
done
