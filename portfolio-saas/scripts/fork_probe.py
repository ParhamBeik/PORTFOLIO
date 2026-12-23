"""Is it safe to load the app once and then fork the worker processes from it?

A database or Redis connection, or a running thread, that exists at the moment of
the fork ends up in two processes, which mixes up answers or hangs. This starts a
second copy of the API and of a Celery worker inside the running backend
container, with production's own settings and flags, looks at the parent at each
fork, and then has the workers do real work at the same time.

Run by test_fork_safety.sh, on a throwaway machine only: it writes made-up prices
and empties the cache.
"""
import collections
import concurrent.futures
import http.client
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time

SEEN = pathlib.Path("/tmp/fork_probe.jsonl")
PORT = 8001
HOST = {"Host": os.environ["ALLOWED_HOSTS"].split(",")[0], "X-Forwarded-Proto": "https"}
API_REPLACE_AFTER = 12
QUEUE = "fork_probe"
TASKS = 300


def sockets():
    """{inode: what it is connected to} for every socket this process holds."""
    known = {}
    for table in ("tcp", "tcp6"):
        for line in pathlib.Path(f"/proc/net/{table}").read_text().splitlines()[1:]:
            part = line.split()
            port = {end: int(part[end].rsplit(":", 1)[1], 16) for end in (1, 2)}
            known[part[9]] = "listening" if part[3] == "0A" else f"port {port[2]}"
    held = {}
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except FileNotFoundError:  # the one that listed the folder
            continue
        if target.startswith("socket:["):
            held[target[8:-1]] = known.get(target[8:-1], "local")
    return held


def note(event, **more):
    line = json.dumps({
        "event": event, "pid": os.getpid(), "sockets": sockets(),
        "threads": len(os.listdir("/proc/self/task")),
        "named": sorted(t.name for t in threading.enumerate()), **more,
    })
    with SEEN.open("a") as out:
        out.write(line + "\n")


def watch_forks(event):
    """Note what the parent holds at each fork.

    Read in the parent right after the fork, by a hook that runs before all others.
    Libraries stop their own threads just before a fork (gunicorn its control
    thread, OpenBLAS its idle ones) and start them again after it, so looking any
    earlier or later would count threads that no fork ever met.
    """
    os.register_at_fork(after_in_parent=lambda: note(event))


# --- the two servers under test -------------------------------------------------

def serve_api():
    from gunicorn.app.wsgiapp import WSGIApplication

    own = pathlib.Path("/proc/1/cmdline").read_text().split("\0")[:-1]
    args = own[next(i for i, a in enumerate(own) if a.endswith("gunicorn")) + 1:]
    for flag, value in (("--bind", f"0.0.0.0:{PORT}"), ("--max-requests", API_REPLACE_AFTER),
                        ("--max-requests-jitter", 4)):
        args[args.index(flag) + 1] = str(value)
    sys.argv = ["gunicorn", *args]
    print("gunicorn", *args, flush=True)
    watch_forks("api fork")

    class Probe(WSGIApplication):
        def load(self):
            app = super().load()

            async def named(scope, receive, send):
                async def tell(message):
                    if message["type"] == "http.response.start":
                        message["headers"] = [*message["headers"], (b"x-worker", str(os.getpid()).encode())]
                    await send(message)
                await app(scope, receive, tell)
            return named

    Probe("%(prog)s [OPTIONS] [APP_MODULE]").run()


def serve_celery():
    watch_forks("celery fork")
    from celery.signals import worker_process_init

    from config.celery import app

    inherited = set()

    def inode(connection):
        return os.readlink(f"/proc/self/fd/{connection.fileno()}")[8:-1]

    def redis_inode(client):
        connection = client.connection_pool.get_connection()
        try:
            return inode(connection._sock)
        finally:
            client.connection_pool.release(connection)

    @worker_process_init.connect(weak=False)
    def started(**_):
        inherited.update(sockets())
        note("celery child")

    @app.task(name="fork_probe.ask")
    def ask(number):
        """Use the database, the cache and the broker, each with this task's own number."""
        from django.core.cache import cache
        from django.db import connection
        from django_redis import get_redis_connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT %s::int", [number])
            stored = cursor.fetchone()[0]
        with app.producer_pool.acquire(block=True) as producer:
            used = {inode(connection.connection), redis_inode(get_redis_connection()), redis_inode(app.backend.client),
                    redis_inode(producer.connection.default_channel.client)}
        cache.set(f"fork_probe:{number}", number, 60)
        passed_on.apply_async([number], queue=QUEUE)
        return [stored, cache.get(f"fork_probe:{number}"), len(used & inherited)]

    @app.task(name="fork_probe.passed_on")
    def passed_on(number):
        from django.core.cache import cache

        cache.set(f"fork_probe:passed_on:{number}", number, 300)

    app.worker_main(["worker", "-l", "error", "--concurrency=4", "-Q", QUEUE, "-n", "fork_probe@%h",
                     "--max-tasks-per-child=10"])


# --- the work -------------------------------------------------------------------

def questions():
    """Sixty different optimizer requests, so that none is answered from the cache."""
    from portfolio.services.optimization import SCENARIOS

    names = [s for s in SCENARIOS if s != "efficient_risk"]  # that one needs a target
    return [{"scenario": names[i % len(names)], "constraints": {
        "max_weight_per_asset": 0.40 + i / 1000, "max_weight_per_class": {}, "max_weight_per_correlation_cluster": 1.0}}
            for i in range(60)]


def weights(status, body):
    answer = json.loads(body)
    return status, answer.get("target_weights"), None if status == 200 else str(answer)[:200]


def seed():
    """A user, 90 days of made-up prices, and each answer worked out in one unforked process."""
    import random
    from datetime import timedelta
    from decimal import Decimal

    import django
    django.setup()
    from django.core.cache import cache
    from django.test import Client
    from django.utils import timezone
    from rest_framework_simplejwt.tokens import RefreshToken

    from accounts.models import User
    from portfolio.models import Asset, Price

    chance, now = random.Random(1), timezone.now()
    for key, first, drift in (("emami_coin", 4e8, .004), ("gold_18k_gram", 6e6, .003),
                              ("quarter_coin", 1e8, .005), ("usd_cash", 63000, .001)):
        asset, price = Asset.objects.get(key=key), first
        for day in range(90):
            price *= 1 + drift + chance.gauss(0, .01)
            row = Price.objects.create(asset=asset, price=Decimal(str(round(price, 4))), source="TEST")
            Price.objects.filter(pk=row.pk).update(fetched_at=now - timedelta(days=89 - day))
    user = User.objects.create_user(email="fork-probe@example.test", password=os.urandom(12).hex())
    access = str(RefreshToken.for_user(user).access_token)
    cache.clear()
    client = Client(headers={"Authorization": f"Bearer {access}", **HOST})
    expected = []
    for question in questions():
        reply = client.post("/api/optimization/", question, content_type="application/json", secure=True)
        expected.append(weights(reply.status_code, reply.content))
    cache.clear()
    pathlib.Path("/tmp/fork_probe_seed.json").write_text(json.dumps(
        {"access": access, "questions": questions(), "expected": expected}))


def start(what):
    SEEN.unlink(missing_ok=True)
    return subprocess.Popen([sys.executable, __file__, what], start_new_session=True)


def stop(server):
    if server.poll() is None:
        server.send_signal(signal.SIGTERM)
        try:
            server.wait(60)
        except subprocess.TimeoutExpired:
            os.killpg(server.pid, signal.SIGKILL)


def seen(event):
    if not SEEN.exists():
        return []
    return [r for r in map(json.loads, SEEN.read_text().splitlines()) if r["event"] == event]


def describe(event, records):
    kinds = collections.Counter(
        (r["threads"], tuple(r["named"]), tuple(sorted(r["sockets"].values()))) for r in records)
    for (threads, named, held), times in kinds.items():
        print(f"{event}, {times} times: {threads} threads {list(named)}, sockets {list(held)}")


def check_api(problems):
    plan = json.loads(pathlib.Path("/tmp/fork_probe_seed.json").read_text())
    solved = sum(status == 200 for status, _, _ in plan["expected"])
    print(f"without a fork: {solved} of {len(plan['expected'])} optimizer requests solved")
    if solved != len(plan["expected"]):
        problems.append(f"the made-up portfolio cannot be solved: {[e for e in plan['expected'] if e[0] != 200][:2]}")
    server = start("serve-api")
    headers = {**HOST, "Authorization": f"Bearer {plan['access']}", "Content-Type": "application/json"}

    def ask(number):
        for _ in range(5):
            began, connection = time.monotonic(), http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
            try:
                connection.request("POST", "/api/optimization/", json.dumps(plan["questions"][number]), headers)
                reply = connection.getresponse()
                return number, reply.getheader("x-worker"), began, time.monotonic(), weights(reply.status, reply.read())
            except (ConnectionResetError, http.client.RemoteDisconnected):
                resets.append(number)  # met a worker that was being replaced: not what is tested here
            finally:
                connection.close()
        raise RuntimeError("five connections in a row were closed")

    resets, answers = [], []
    try:
        for _ in range(120):
            try:
                connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
                connection.request("GET", "/api/health/", headers=HOST)
                if connection.getresponse().status == 200:
                    break
            except OSError:
                time.sleep(.5)
        with concurrent.futures.ThreadPoolExecutor(9) as visitors:
            for job in [visitors.submit(ask, n) for n in range(len(plan["questions"]))]:
                try:
                    answers.append(job.result())
                except Exception as error:  # a hang shows up here, as a timeout
                    problems.append(f"optimizer request failed: {type(error).__name__} {error}")
    finally:
        stop(server)
    together = max((len({w for _, w, b, e, _ in answers if b <= moment <= e}) for _, _, moment, _, _ in answers), default=0)
    wrong = [n for n, _, _, _, (status, got, _) in answers
             if status != 200 or got.keys() != plan["expected"][n][1].keys()
             or any(abs(got[k] - plan["expected"][n][1][k]) > 1e-4 for k in got)]
    print(f"with forked workers: {len(answers)} of {len(plan['questions'])} answered, {len(wrong)} with other weights, by "
          f"{len({w for _, w, _, _, _ in answers})} workers, up to {together} solving at the same moment, "
          f"slowest {max((e - b for _, _, b, e, _ in answers), default=0):.1f} s, {len(resets)} asked again")
    for n in wrong[:3]:
        print("  expected", plan["expected"][n], "got", next(a[4] for a in answers if a[0] == n))
    if wrong:
        problems.append(f"{len(wrong)} answers differ from an unforked process")
    if together < 3:
        problems.append("the three workers never solved at the same moment, so this proves nothing")

    forks = seen("api fork")
    describe("API parent at a fork", forks)
    if len(forks) < 4:
        problems.append("no API worker was replaced, so this proves nothing")
    for fork in forks:
        if fork["threads"] != 1 or list(fork["sockets"].values()) != ["listening"]:
            problems.append("the API parent held a thread or a connection at a fork")
            break


def check_celery(problems):
    import django
    django.setup()
    from django.core.cache import cache

    from config.celery import app

    server = start("serve-celery")
    right = passed = 0
    try:
        jobs = [app.send_task("fork_probe.ask", args=[n], queue=QUEUE) for n in range(TASKS)]
        for number, job in enumerate(jobs):
            right += job.get(timeout=90) == [number, number, 0]
        for _ in range(60):
            passed = sum(cache.get(f"fork_probe:passed_on:{n}") == n for n in range(TASKS))
            if passed == TASKS:
                break
            time.sleep(.5)
    finally:
        stop(server)
    print(f"Celery: {right} of {TASKS} tasks got their own answer back over connections of their own, {passed} of {TASKS} passed one on")
    if right != TASKS or passed != TASKS:
        problems.append("a Celery task got a wrong answer, or used a connection it shares with its parent")
    forks, children = seen("celery fork"), seen("celery child")
    describe("Celery parent at a fork", forks)
    describe("Celery child, just started", children)
    if len(forks) <= 4:
        problems.append("no Celery process was replaced, so this proves nothing")
    # The parent must talk to the broker, and a child keeps the inherited copy open
    # (Celery has always done so); the tasks above check that it never uses one.
    if any(r["threads"] != 1 or set(r["sockets"].values()) - {"local", "port 6379"} for r in forks):
        problems.append("the Celery parent ran a thread or held a database connection at a fork")


if __name__ == "__main__":
    sys.path.insert(0, "/app")
    what = sys.argv[1]
    if what == "check":
        found = []
        subprocess.run([sys.executable, __file__, "seed"], check=True)
        check_api(found)
        check_celery(found)
        for problem in found:
            print(f"::error::{problem}")
        sys.exit(bool(found))
    {"seed": seed, "serve-api": serve_api, "serve-celery": serve_celery}[what]()
