#!/usr/bin/env python3
"""Pretend to be visitors while a release runs, then say what they noticed.

    release_probe.py https://portfolio.test RESULT.json   (stop it with SIGTERM)

Three visitors ask about ten times a second, each time on a new connection:
one opens the page and the script it names, one reads the API, one posts a
sign-in. Any answer below 500 counts, except that the page and its script must
be 200. Standard library only: used by test_release_gap.sh.
"""
import datetime
import json
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.request

base, out = sys.argv[1].rstrip("/"), sys.argv[2]
stop = threading.Event()
for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, lambda *_: stop.set())


def fetch(path, data=None):
    request = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, ""


def page():
    status, html = fetch("/")
    script = re.search(r'src="(/assets/[^"]+\.js)"', html)
    if status != 200 or not script:
        return f"page {status}"
    status, _ = fetch(script[1])
    return None if status == 200 else f"script {status}"


def api():
    status, _ = fetch("/api/health/ready/")
    return None if status == 200 else f"api {status}"


def sign_in():
    status, _ = fetch("/api/auth/login/", b'{"email":"nobody@example.com","password":"wrong"}')
    return None if status < 500 else f"sign-in {status}"


def visit(name, ask, result):
    began = last_good = time.monotonic()
    requests, silence, slowest, failures, failed_at = 0, 0.0, 0.0, {}, []
    while not stop.is_set():
        start = time.monotonic()
        try:
            problem = ask()
        except Exception as error:  # refused, reset, timed out: all the same to a visitor
            problem = type(error).__name__
        now = time.monotonic()
        requests += 1
        if problem:
            failures[problem] = failures.get(problem, 0) + 1
            failed_at.append(f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S.%f} {name}: {problem}")
        else:
            slowest = max(slowest, now - start)
            silence = max(silence, now - last_good)
            last_good = now
        stop.wait(max(0, 0.1 - (now - start)))
    silence = max(silence, time.monotonic() - last_good)
    result[name] = {
        "requests": requests, "failed": sum(failures.values()), "failures": failures,
        "failed_at": failed_at,
        "longest_silence_s": round(silence, 1), "slowest_answer_s": round(slowest, 1),
        "watched_s": round(time.monotonic() - began),
    }


result = {}
threads = [threading.Thread(target=visit, args=(name, ask, result))
           for name, ask in (("page", page), ("api", api), ("sign-in", sign_in))]
for thread in threads:
    thread.start()
while not stop.is_set():
    time.sleep(0.2)
for thread in threads:
    thread.join()
with open(out, "w") as handle:
    json.dump(result, handle)
