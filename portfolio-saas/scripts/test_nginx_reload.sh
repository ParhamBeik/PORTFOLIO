#!/usr/bin/env bash
# Reload the site's nginx again and again while visitors read and post through
# Caddy, and fail if one of them gets an error. deploy.sh reloads nginx a few
# times per release, too rarely for test_release_gap.sh to catch a small gap.
# For GitHub (release-test.yml) only. Expects the image test-frontend:a.
#
#   RELOADS=300 test_nginx_reload.sh      (RELOADS=0 asks without reloading)
set -Eeuo pipefail
[[ "${CI:-}" == "true" ]] || { echo "only for a throwaway CI machine" >&2; exit 1; }
reloads="${RELOADS:-300}"
work="$(mktemp -d)"
trap 'docker rm -f reload-edge reload-nginx reload-api >/dev/null 2>&1; docker network rm reload-test >/dev/null 2>&1' EXIT

# Same Caddy image and proxy lines as test_release_gap.sh. The backend is a
# stand-in that refuses every sign-in, so only Caddy and nginx are tested.
cat >"${work}/Caddyfile" <<'D'
:80 {
	reverse_proxy reload-nginx:80 {
		flush_interval -1
	}
}
D
docker network create reload-test >/dev/null
docker run -d --name reload-api --network reload-test --network-alias backend caddy:2-alpine \
  caddy respond --listen :8000 --status 401 >/dev/null
docker run -d --name reload-nginx --network reload-test test-frontend:a >/dev/null
docker run -d --name reload-edge --network reload-test -p 127.0.0.1:8080:80 \
  -v "${work}/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2-alpine >/dev/null
for _ in $(seq 30); do
  [[ "$(curl -s -o /dev/null -w '%{http_code}' -d '{}' http://127.0.0.1:8080/api/auth/login/ || true)" == 401 ]] && break
  sleep 1
done

cat >"${work}/visitors.py" <<'P'
"""Eight visitors read and eight post, about 500 requests a second, until SIGTERM.

Not faster: nginx opens a new connection to the backend for each request, and
a container has 28,000 ports to do that from, each blocked for a minute after.
"""
import collections, datetime, http.client, signal, sys, threading

stop, asked, failed = threading.Event(), collections.Counter(), collections.Counter()
signal.signal(signal.SIGTERM, lambda *_: stop.set())


def visit(method, body):
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
    while not stop.is_set():
        try:
            connection.request(method, "/api/auth/login/", body)
            answer = connection.getresponse()
            answer.read()
            problem = None if answer.status == 401 else str(answer.status)
        except Exception as error:
            problem = type(error).__name__
            connection.close()
        stop.wait(0.03)
        asked[threading.current_thread().name] += 1
        if problem:
            failed[method] += 1
            print(f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S.%f} {method} {problem}", flush=True)


threads = [threading.Thread(target=visit, args=ask) for ask in [("GET", None), ("POST", b'{"email":"nobody"}')] * 8]
for thread in threads:
    thread.start()
stop.wait()
for thread in threads:
    thread.join()
for number, method in enumerate(("GET", "POST")):
    total = sum(asked[thread.name] for thread in threads[number::2])
    print(f"{method}: {failed[method]} of {total} failed")
sys.exit(1 if failed or len(asked) < len(threads) else 0)
P
/usr/bin/python3 "${work}/visitors.py" >"${work}/visitors.log" &
visitors=$!
sleep 2
docker exec reload-nginx sh -c "for _ in \$(seq ${reloads}); do nginx -s reload 2>/dev/null || exit 1; sleep 0.1; done"
sleep 2
kill "${visitors}"
rc=0
wait "${visitors}" || rc=$?

echo "${reloads} nginx reloads while visitors kept asking:"
tail -2 "${work}/visitors.log" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
if ((rc)); then
  echo "First failures (UTC):"
  head -20 "${work}/visitors.log"
  echo "What Caddy said, and how often:"
  docker logs reload-edge 2>&1 | jq -Rr 'fromjson? | select(.level == "error") | "\(.request.method) \(.status) \(.msg)"' \
    | sed -E 's/[0-9.]+:[0-9]+->/…->/g' | sort | uniq -c | sort -rn | head
  echo "What nginx said, and how often:"
  docker logs reload-nginx 2>&1 | sed -nE 's/.*\[(error|crit|alert|emerg)\] [0-9#]+: (\*[0-9]+ )?(.*)/\1 \3/p' \
    | sed -E 's/, client:.*//' | sort | uniq -c | sort -rn | head
  echo "::error::A visitor got an error while nginx reloaded"
fi
exit "${rc}"
