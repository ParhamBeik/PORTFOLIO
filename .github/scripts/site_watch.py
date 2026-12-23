#!/usr/bin/env python3
"""Ask the public sites from outside the server, and keep one GitHub issue about it.

    site_watch.py            # what .github/workflows/site-watch.yml runs
    site_watch.py --dry-run  # look, print what it would do, write nothing

An issue is opened when an address stops answering, gets a comment only when the
list of problems changes, and is closed when everything is back. The repository
is public: the issue holds addresses and times, nothing about the cause.

Standard library plus the `gh` tool that GitHub's machines have.
Tests, without network or GitHub: test_site_watch.py.
"""
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ADDRESSES = (
    "https://portfolio.parhambm.ir/",
    "https://portfolio.parhambm.ir/api/health/ready/",
    # 503 when no price arrived for 15 minutes. Gold, currency and crypto are
    # fetched day and night, so a closed stock exchange does not trip it.
    "https://portfolio.parhambm.ir/api/health/prices/",
    "https://bama.parhambm.ir/",
)
CERTIFICATE_DAYS = 14
# A release can pause a site for 100 seconds; only a longer silence counts.
KEEP_TRYING_SECONDS = 300
PAUSE_SECONDS = 30
TEHRAN = timezone(timedelta(hours=3, minutes=30))
MARKER = re.compile(r"<!-- site-watch (.*?) -->")


def answers(address):
    """True when a visitor would get an answer. The log names the kind of failure only."""
    request = urllib.request.Request(address, headers={"User-Agent": "site-watch"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = response.status
    except urllib.error.HTTPError as error:
        result = error.code
    except Exception as error:  # refused, timed out, bad certificate: no page either way
        result = type(error).__name__
    print(f"{result} {address}", flush=True)
    # 429 = "you ask too often": the site is up.
    return result in (200, 429)


def certificate_end(host):
    """When the certificate runs out, or None if it cannot be read (then the site itself is down)."""
    try:
        with socket.create_connection((host, 443), timeout=20) as raw, \
                ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            end = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
    except OSError:
        return None
    return datetime.fromtimestamp(end, timezone.utc)


def find_problems(now):
    silent = list(ADDRESSES)
    give_up = time.monotonic() + KEEP_TRYING_SECONDS
    while silent := [address for address in silent if not answers(address)]:
        if time.monotonic() >= give_up:
            break
        time.sleep(PAUSE_SECONDS)
    problems = [f"{address} does not answer as it should" for address in silent]
    for host in sorted({address.split("/")[2] for address in ADDRESSES}):
        end = certificate_end(host)
        if end and end - now < timedelta(days=CERTIFICATE_DAYS):
            problems.append(f"https://{host}/ has a certificate that ends on {end:%Y-%m-%d}")
    return problems


def gh(method, path, **fields):
    command = ["gh", "api", "-X", method, f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    for key, value in fields.items():
        command += ["-f", f"{key}={value}"]
    return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)


def dry_gh(method, path, **fields):
    if method == "GET":
        return gh(method, path, **fields)
    print(f"dry run, not sent: {method} {path} {fields}")
    return {}


def lines(problems):
    return "".join(f"- {problem}\n" for problem in problems)


def report(problems, now, api):
    """Bring the one issue in line with `problems`."""
    clock = f"{now.astimezone(TEHRAN):%Y-%m-%d %H:%M} Tehran time"
    # Anyone can open an issue here, so only the workflow's own count.
    issues = api("GET", "issues", state="open", creator="github-actions[bot]", per_page="100")
    issue = next((i for i in issues if MARKER.search(i["body"] or "")), None)
    if not issue:
        if problems:
            hosts = " and ".join(sorted({p.split("/")[2] for p in problems}))
            fields = {
                "title": f"Site check: problem with {hosts}",
                "body": f"Seen from outside Iran, {clock}:\n\n{lines(problems)}\n"
                        "This closes by itself when everything is back.\n\n"
                        f"<!-- site-watch {json.dumps(problems)} -->",
                # Being assigned is what makes GitHub notify the owner.
                "assignees[]": os.environ["GITHUB_REPOSITORY_OWNER"],
            }
            api("POST", "issues", **fields)
        return
    path = f"issues/{issue['number']}"
    if not problems:
        api("POST", f"{path}/comments", body=f"Everything is back, {clock}.")
        api("PATCH", path, state="closed")
    elif problems != json.loads(MARKER.search(issue["body"])[1]):
        # Comment first: if the next call fails, the news is repeated, not lost.
        api("POST", f"{path}/comments", body=f"Changed, {clock}. Problems now:\n\n{lines(problems)}")
        marker = f"<!-- site-watch {json.dumps(problems)} -->"
        api("PATCH", path, body=MARKER.sub(lambda _: marker, issue["body"]))


if __name__ == "__main__":
    found = find_problems(datetime.now(timezone.utc))
    print(lines(found) or "everything answers")
    report(found, datetime.now(timezone.utc), dry_gh if "--dry-run" in sys.argv[1:] else gh)
