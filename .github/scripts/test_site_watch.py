#!/usr/bin/env python3
"""python3 .github/scripts/test_site_watch.py -- no network, no GitHub, no real site."""
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import site_watch

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
FAR = NOW + timedelta(days=60)


class FakeGitHub:
    def __init__(self):
        self.issues, self.comments = [], []

    def __call__(self, method, path, **fields):
        if method == "GET":
            assert fields["creator"] == "github-actions[bot]"
            return [i for i in self.issues if i["state"] == fields["state"]]
        if path == "issues":
            self.issues.append({"number": len(self.issues) + 1, "state": "open", **fields})
        elif path.endswith("/comments"):
            self.comments.append(fields["body"])
        else:
            self.issues[int(path.split("/")[1]) - 1].update(fields)
        return {}


class Site(BaseHTTPRequestHandler):
    """Answers each path with its next status; the last one repeats."""
    plan = {}

    def do_GET(self):
        steps = self.plan[self.path]
        self.send_response(steps.pop(0) if len(steps) > 1 else steps[0])
        self.end_headers()

    def log_message(self, *args):
        pass


class SiteWatch(unittest.TestCase):
    def setUp(self):
        server = HTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.certificate = FAR
        self.clock = 0.0
        self.github = FakeGitHub()
        for patch in (
            mock.patch.object(site_watch, "ADDRESSES", (f"{self.base}/", f"{self.base}/prices/")),
            mock.patch.object(site_watch, "certificate_end", lambda host: self.certificate),
            mock.patch.object(site_watch.time, "monotonic", lambda: self.clock),
            mock.patch.object(site_watch.time, "sleep", self.sleep),
            mock.patch.dict(site_watch.os.environ, GITHUB_REPOSITORY_OWNER="owner"),
            mock.patch("builtins.print"),
        ):
            self.enterContext(patch)

    def sleep(self, seconds):
        self.clock += seconds

    def run_once(self, page=(200,), prices=(200,)):
        Site.plan = {"/": list(page), "/prices/": list(prices)}
        site_watch.report(site_watch.find_problems(NOW), NOW, self.github)

    def open_issues(self):
        return [i for i in self.github.issues if i["state"] == "open"]

    def test_down_still_down_and_back(self):
        self.run_once()
        self.assertEqual(self.github.issues, [])

        self.run_once(page=[503])
        self.assertGreaterEqual(self.clock, 300, "gave up before a release could have finished")
        self.assertEqual(len(self.open_issues()), 1)
        issue = self.open_issues()[0]
        self.assertIn(f"{self.base}/ does not", issue["body"])
        self.assertNotIn("503", issue["body"])
        self.assertIn("2026-12-23 15:30 Tehran", issue["body"])
        self.assertEqual(issue["assignees[]"], "owner")

        self.run_once(page=[503])
        self.run_once(page=[503])
        self.assertEqual((len(self.github.issues), self.github.comments), (1, []), "still down: silence")

        self.run_once()
        self.assertEqual(self.open_issues(), [])
        self.assertEqual(len(self.github.comments), 1)
        self.run_once()
        self.assertEqual((len(self.github.issues), len(self.github.comments)), (1, 1))

        self.run_once(page=[503])
        self.assertEqual(len(self.open_issues()), 1, "a second outage is a new issue")

    def test_a_release_pause_is_not_an_outage(self):
        self.run_once(page=[502, 502, 502, 502, 200])  # 120 seconds
        self.assertEqual(self.github.issues, [])

    def test_too_many_requests_is_not_an_outage(self):
        self.run_once(prices=[429])
        self.assertEqual(self.github.issues, [])

    def test_no_server_at_all(self):
        with mock.patch.object(site_watch, "ADDRESSES", ("http://127.0.0.1:1/",)):
            self.run_once()
        self.assertEqual(len(self.open_issues()), 1)

    def test_a_change_while_open_is_told_once(self):
        self.run_once(page=[503])
        self.run_once(page=[503], prices=[503])
        self.run_once(page=[503], prices=[503])
        self.assertEqual((len(self.github.issues), len(self.github.comments)), (1, 1))
        self.assertIn("/prices/", self.github.comments[0])

    def test_certificate(self):
        self.certificate = NOW + timedelta(days=15)
        self.run_once()
        self.assertEqual(self.github.issues, [])
        self.certificate = NOW + timedelta(days=13)
        self.run_once()
        self.assertIn("ends on 2027-01-05", self.open_issues()[0]["body"])

    def test_somebody_elses_issue_is_left_alone(self):
        self.github.issues.append({"number": 1, "state": "open", "body": None})
        self.run_once()
        self.assertEqual(self.open_issues()[0], {"number": 1, "state": "open", "body": None})


if __name__ == "__main__":
    unittest.main()
