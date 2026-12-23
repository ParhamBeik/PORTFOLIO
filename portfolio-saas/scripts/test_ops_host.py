#!/usr/bin/env python3
"""Checks for the server's own scripts: ops_check.sh, host_alert.py, ops/host/*.

Stdlib only, no Docker and no network: `docker` is a stub and mail goes to a
socket on localhost. The tests that need flock/GNU tools run on Linux (CI).
    python3 scripts/test_ops_host.py
"""
import fcntl
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
HOST = SCRIPTS.parent / "ops" / "host"
LINUX = shutil.which("flock") is not None
SERVICES = (
    "db redis broker minio backend celery_worker_live celery_worker_archive "
    "celery_worker_codal celery_worker_quant celery_beat frontend"
).split()


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


host_alert = load(SCRIPTS / "host_alert.py", "host_alert")


class FakeMail:
    """Just enough SMTP to accept messages and keep them."""

    def __init__(self):
        self.messages = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn, conn.makefile("rwb") as io:
                def say(line):
                    io.write(line + b"\r\n")
                    io.flush()

                say(b"220 fake")
                body = None
                for raw in io:
                    line = raw.rstrip(b"\r\n")
                    if body is not None:
                        if line == b".":
                            self.messages.append(b"\n".join(body).decode())
                            body = None
                            say(b"250 ok")
                        else:
                            body.append(line)
                    elif line.upper() == b"DATA":
                        body = []
                        say(b"354 go")
                    elif line.upper() == b"QUIT":
                        say(b"221 bye")
                        break
                    else:
                        say(b"250 ok")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))


class EmailAlerts(Case):
    def setUp(self):
        super().setUp()
        self.mail = FakeMail()
        self.addCleanup(self.mail.sock.close)
        self.enterContext(mock.patch.dict(os.environ, HOST_ALERT_STATE_DIR=str(self.tmp / "sent")))
        self.config = dict.fromkeys(host_alert.KEYS + host_alert.EMAIL_KEYS, "") | {
            "ALERT_EMAIL_TO": "me@example.test", "DEFAULT_FROM_EMAIL": "server@example.test",
            "EMAIL_HOST": "relay.test", "EMAIL_PORT": str(self.mail.port), "EMAIL_USE_TLS": "0",
        }
        real = socket.create_connection
        self.enterContext(mock.patch("socket.create_connection", lambda addr, *a, **k: real(("127.0.0.1", addr[1]), *a, **k)))

    def send(self, detail, event="host-ops-check"):
        return host_alert.send(self.config, event, {"host": "vps", "detail": detail})

    def test_the_mail_arrives_and_repeats_are_held_for_a_day(self):
        self.assertEqual(self.send("disk usage 88%"), (True, True))
        self.assertIn("Subject: [server] Server check failed", self.mail.messages[0])
        self.assertIn("disk usage 88%", self.mail.messages[0])
        self.assertIn("To: me@example.test", self.mail.messages[0])

        self.send("disk usage 89%")
        self.assertEqual(len(self.mail.messages), 1, "same problem, new number: no second mail")
        self.send("disk usage 89%;service celery_beat is not running")
        self.assertEqual(len(self.mail.messages), 2, "a new problem is mailed at once")

        for marker in (self.tmp / "sent").iterdir():
            os.utime(marker, (0, time.time() - host_alert.EMAIL_REPEAT_SECONDS - 1))
        self.send("disk usage 90%")
        self.assertEqual(len(self.mail.messages), 3, "still broken a day later: remind")

    def test_a_test_alert_is_never_held_back(self):
        self.send("hello", "test-alert")
        self.send("hello", "test-alert")
        self.assertEqual(len(self.mail.messages), 2)

    def test_a_failed_send_is_retried_and_does_not_print_the_password(self):
        self.config |= {"EMAIL_HOST_USER": "u", "EMAIL_HOST_PASSWORD": "sekret"}
        with mock.patch.object(host_alert, "_send_email", side_effect=OSError("sekret")), \
                mock.patch("sys.stderr") as err:
            self.assertEqual(self.send("x"), (False, True))
        self.assertNotIn("sekret", str(err.mock_calls))
        self.config["EMAIL_HOST_USER"] = ""
        self.assertEqual(self.send("x"), (True, True))

    def test_what_is_missing_is_named(self):
        self.config |= {"ALERT_EMAIL_TO": "", "EMAIL_HOST": "localhost"}
        self.assertEqual(host_alert.email_missing(self.config), ["ALERT_EMAIL_TO", "EMAIL_HOST"])
        self.assertEqual(self.send("x"), (False, False))


class Collector(Case):
    def setUp(self):
        super().setUp()
        self.collect = load(HOST / "datamoat-collect.py", "collect")
        self.collect.STATE_DIR = str(self.tmp)
        self.collect.THROTTLE_STATE = str(self.tmp / "throttle")
        self.calls = 0

    def source(self, result):
        def run():
            self.calls += 1
            if isinstance(result, Exception):
                raise result
            return result
        self.collect.COLLECTORS["tsetmc"] = run

    def test_it_pauses_only_when_the_guard_has_stopped_the_workers(self):
        for state, paused in (("STOPPED 0", True), ("STOPPED 2", True), ("SOFT 0", False), ("OK 0", False)):
            (self.tmp / "throttle").write_text(state)
            self.assertEqual(self.collect.is_throttled(), paused, state)

    def test_a_dead_source_slows_down_and_recovers(self):
        self.source(TimeoutError("timed out"))
        with mock.patch("builtins.print") as out:
            for _ in range(20):
                self.assertIsNone(self.collect.run_source("tsetmc"))
        self.assertEqual((self.calls, out.call_count), (5, 5), "five tries, one line each, then quiet")
        self.assertTrue((self.tmp / "tsetmc.ok").exists(), "the 4-day clock starts at the first failure")

        old = time.time() - self.collect.RETRY_SECONDS
        os.utime(self.tmp / "tsetmc.fails", (old, old))
        os.utime(self.tmp / "tsetmc.ok", (0, 0))
        self.source(3945)
        self.assertEqual(self.collect.run_source("tsetmc"), 3945)
        self.assertFalse((self.tmp / "tsetmc.fails").exists())
        self.assertGreater((self.tmp / "tsetmc.ok").stat().st_mtime, old)


# Behaves like dockerd 29 where it matters: `update --cpus=0` succeeds and changes
# nothing (moby daemon/container/container_unix.go: `if resources.NanoCPUs != 0`).
FAKE_DOCKER = """#!/usr/bin/env python3
import json, sys
path = {path!r}
data = json.load(open(path))
cmd, ref = sys.argv[1], sys.argv[-1]
if data["down"]:
    sys.exit("Cannot connect to the Docker daemon")
name = next((n for n, c in data["containers"].items() if ref in (n, c["id"])), None)
if name is None:
    sys.exit("Error: No such object: " + ref)
box = data["containers"][name]
if cmd == "inspect":
    out = sys.argv[sys.argv.index("-f") + 1]
    for key, value in (("{{.Id}}", box["id"]), ("{{.HostConfig.NanoCpus}}", box["nano"]),
                       ("{{.State.Running}}", str(box["running"]).lower())):
        out = out.replace(key, str(value))
    print(out)
elif cmd == "update":
    if data["update_fails"]:
        sys.exit("update failed")
    cpus = float(next(a for a in sys.argv if a.startswith("--cpus=")).split("=")[1])
    if cpus > 4:
        sys.exit("range of CPUs is from 0.01 to 4.00")
    box["nano"] = int(cpus * 1e9) or box["nano"]
elif cmd in ("start", "stop"):
    box["running"] = cmd == "start"
json.dump(data, open(path, "w"))
"""


class ThrottleGuard(Case):
    QUANT, ML = "portfolio-saas-celery_worker_quant-1", "bama-ml"
    CODAL, ARCHIVE = "portfolio-saas-celery_worker_codal-1", "portfolio-saas-celery_worker_archive-1"

    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.tmp / "run").mkdir()
        (self.tmp / "proc" / "pressure").mkdir(parents=True)
        (self.tmp / "proc" / "meminfo").write_text("MemAvailable: 2000000 kB\n")
        self.db = self.tmp / "docker.json"
        self.write(down=False, update_fails=False, containers={
            name: {"id": f"{name}-id1", "nano": nano, "running": True}
            for name, nano in ((self.QUANT, 2200000000), (self.ML, 0), (self.CODAL, 0), (self.ARCHIVE, 0))})
        for tool, body in (("docker", FAKE_DOCKER.replace("{path!r}", repr(str(self.db)))),
                           ("df", "#!/bin/sh\necho Filesystem\necho /dev/vda1 100000000 78000000 22000000 78% /\n"),
                           ("nproc", "#!/bin/sh\necho 4\n")):
            (self.bin / tool).write_text(body)
            (self.bin / tool).chmod(0o755)
        # The guard has fixed paths; point a copy of it at this folder.
        text = (HOST / "vps-throttle-guard.sh").read_text()
        self.guard = self.tmp / "guard.sh"
        self.guard.write_text(text.replace("/run/", f"{self.tmp}/run/").replace("/proc/", f"{self.tmp}/proc/"))

    def read(self):
        return json.loads(self.db.read_text())

    def write(self, **changes):
        data = self.read() if self.db.exists() else {}
        self.db.write_text(json.dumps(data | changes))

    def cpus(self):
        return {name: box["nano"] / 1e9 for name, box in self.read()["containers"].items()}

    def minutes(self, count, busy=False):
        (self.tmp / "proc" / "pressure" / "io").write_text(f"some avg10=1 avg60={90 if busy else 1}.00 avg300=1 total=1\n")
        out = ""
        for _ in range(count):
            result = subprocess.run(["bash", str(self.guard)], capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"})
            self.assertEqual(result.returncode, 0, result.stderr)
            out += result.stdout
        return out

    def test_a_container_without_a_limit_gets_every_core_back(self):
        self.minutes(2, busy=True)
        self.assertEqual(set(self.cpus().values()), {0.25})
        self.minutes(3)
        self.assertEqual(self.cpus(), {self.QUANT: 2.2, self.ML: 4, self.CODAL: 4, self.ARCHIVE: 4})
        self.minutes(1, busy=True)
        self.minutes(3)
        self.assertEqual(self.cpus()[self.QUANT], 2.2)
        self.assertEqual(self.cpus()[self.CODAL], 4)

    def test_a_limit_left_behind_by_the_old_guard_is_not_taken_as_the_original(self):
        containers = self.read()["containers"]
        containers[self.CODAL]["nano"] = 250000000
        self.write(containers=containers)
        self.minutes(1, busy=True)
        self.minutes(3)
        self.assertEqual(self.cpus()[self.CODAL], 4)

    def test_a_failed_restore_is_logged_and_tried_again(self):
        for broken in ("update_fails", "down"):
            with self.subTest(broken):
                self.minutes(1, busy=True)
                self.minutes(2)
                self.write(**{broken: True})
                self.assertIn(f"THROTTLE_RESTORE_FAILED target={self.CODAL}", self.minutes(1))
                self.assertEqual(self.cpus()[self.CODAL], 0.25)
                self.write(**{broken: False})
                self.minutes(1)
                self.assertEqual(self.cpus(), {self.QUANT: 2.2, self.ML: 4, self.CODAL: 4, self.ARCHIVE: 4})

    def test_a_release_during_the_limit_restores_the_new_containers_own_values(self):
        self.minutes(1, busy=True)
        containers = self.read()["containers"]
        containers[self.QUANT] = {"id": "quant-id2", "nano": 3000000000, "running": True}
        self.write(containers=containers)
        self.minutes(1, busy=True)
        self.assertEqual(self.cpus()[self.QUANT], 0.25)
        containers = self.read()["containers"]
        containers[self.CODAL] = {"id": "codal-id2", "nano": 1500000000, "running": True}
        self.write(containers=containers)
        out = self.minutes(3)
        self.assertEqual(self.cpus()[self.QUANT], 3, "limited after the release: its own value")
        self.assertEqual(self.cpus()[self.CODAL], 1.5, "never limited: left alone")
        self.assertNotIn("FAILED", out)
        self.assertEqual([p.name for p in (self.tmp / "run").iterdir()], ["vps-throttle.state"])


@unittest.skipUnless(LINUX, "needs flock and GNU tools")
class ShellScripts(Case):
    def setUp(self):
        super().setUp()
        self.app = self.tmp / "app"
        (self.app / "scripts").mkdir(parents=True)
        (self.app / "docker-compose.prod.yml").write_text("")
        self.env_file = self.app / ".env.production"
        self.env_file.write_text("ARCHIVE_WORKER_ENABLED=1\nCODAL_WORKER_ENABLED=1\n")
        self.alerts = self.tmp / "alerts"
        # Stands in for host_alert.py: keeps the event and the detail.
        (self.app / "scripts" / "host_alert.py").write_text(
            f"import sys\nopen({str(self.alerts)!r}, 'a').write('|'.join(sys.argv[-2:]) + '\\n')\n")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.state = self.tmp / "throttle"
        self.moat = self.tmp / "moat"
        self.moat.mkdir()
        self.marker = self.tmp / "release"
        self.docker(SERVICES)

    def docker(self, running, unhealthy=()):
        lines = "".join(f"echo {s}\n" for s in running)
        health = "".join(f"echo {s} {'unhealthy' if s in unhealthy else 'healthy'}\n" for s in running)
        stub = self.bin / "docker"
        stub.write_text(f'#!/bin/bash\nif [[ "$*" == *--services* ]]; then\n{lines}:\nelse\n{health}:\nfi\n')
        stub.chmod(0o755)

    def run_script(self, script, *args, **env):
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, timeout=60, env={
            **os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "PROJECT_DIR": str(self.app),
            "PORTFOLIO_DIR": str(self.app), "THROTTLE_STATE_FILE": str(self.state), "RELEASE_MARKER": str(self.marker),
            "DATAMOAT_STATE_DIR": str(self.moat), "DISK_USAGE_THRESHOLD_PERCENT": "101", "RECHECK_SECONDS": "0", **env})

    def check(self, **env):
        """The problems ops_check reports, without the backup lines (no backups in CI)."""
        self.alerts.unlink(missing_ok=True)
        self.run_script(SCRIPTS / "ops_check.sh", **env)
        detail = self.alerts.read_text().strip().split("|", 1)[1] if self.alerts.exists() else ""
        return [p for p in detail.split(";") if p and not p.startswith("no fresh backup")]

    def test_healthy_stopped_and_hung_services(self):
        self.assertEqual(self.check(), [])
        self.docker([s for s in SERVICES if s != "celery_worker_quant"], unhealthy=["celery_worker_live"])
        self.assertEqual(sorted(self.check()), [
            "service celery_worker_live is running but not responding",
            "service celery_worker_quant is not running"])

    def test_a_release_explains_stopped_services_until_it_is_stuck(self):
        self.docker(["db", "redis", "broker", "minio"])
        with open(self.env_file) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.check(), [])
            stuck = self.check()
            self.assertEqual(stuck[0], "a release has been running for over an hour")
            self.assertIn("service backend is not running", stuck)
        self.assertIn("service backend is not running", self.check())
        self.assertFalse(self.marker.exists())

    def test_the_check_never_keeps_the_release_lock(self):
        self.check()
        with open(self.env_file) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_guard_stop_disk_and_old_collector_are_reported(self):
        self.state.write_text("STOPPED 0\n")
        self.docker([s for s in SERVICES if s not in ("celery_worker_archive", "celery_worker_codal", "celery_worker_quant")])
        (self.moat / "tsetmc.ok").touch()
        os.utime(self.moat / "tsetmc.ok", (0, time.time() - 5 * 86400))
        (self.moat / "tgju.ok").touch()
        problems = self.check(DISK_USAGE_THRESHOLD_PERCENT="0")
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("disk usage", problems[0])
        self.assertIn("background workers are stopped", problems[1])
        self.assertEqual(problems[2], "collector tsetmc has saved nothing for 4 days")

    def test_a_failed_backup_alerts_and_names_the_step(self):
        (self.bin / "docker").write_text("#!/bin/bash\nexit 1\n")
        result = self.run_script(HOST / "vps-backup.sh", BACKUP_ROOT=str(self.tmp / "backups"), MIN_FREE_KB="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backup-failed|nightly backup stopped at: reading database names", self.alerts.read_text())

    def test_export_waits_for_a_calm_server_then_says_it_skipped(self):
        for state in ("SOFT 0", "STOPPED 1"):
            self.state.write_text(state)
            result = self.run_script(HOST / "vps-export-monthly.sh", "2026-11", EXPORT_WAIT_MINUTES="0")
            self.assertEqual(result.returncode, 1)
            self.assertIn("SKIP_EXPORT 2026-11", result.stderr)
        self.assertIn("export-failed|monthly export for 2026-11", self.alerts.read_text())

    def images(self, listed):
        """A docker that lists `listed` (created, name, tag, id) and logs what it is told to do."""
        log = self.tmp / "docker.log"
        log.write_text("")
        (self.tmp / "images").write_text("".join("\t".join(row) + "\n" for row in listed))
        (self.bin / "docker").write_text(f"""#!/bin/bash
echo "$*" >>{log}
case "$1 $2" in
  "create --pull") echo "held-$4" ;;
  "images --format") cat {self.tmp}/images ;;
  "image inspect") [[ "$3" != *frontend:two ]] ;;  # a name the prune took
  "images --filter") cut -f2 {self.tmp}/images | grep ^ghcr ;;
  "images ghcr"*) awk -F'\\t' -v r="$2" '$2 == r {{print $1 "\\t" $2 ":" $3}}' {self.tmp}/images ;;
esac
""")
        return lambda: log.read_text().splitlines()

    def test_the_weekly_clean_up_keeps_what_a_roll_back_needs(self):
        app, site = "ghcr.io/parhambeik/portfolio-backend", "ghcr.io/parhambeik/portfolio-frontend"
        log = self.images([
            ("2026-12-01", app, "one", "a1"), ("2026-12-03", app, "three", "a3"), ("2026-12-02", app, "two", "a2"),
            # The site did not change in the last two releases: one image, two tags.
            ("2026-12-02", site, "three", "s2"), ("2026-12-02", site, "two", "s2"), ("2026-12-01", site, "one", "s1"),
            ("2026-12-01", "local/portfolio-deps", "x", "d1"), ("2026-12-01", "postgres", "16", "p1"),
        ])
        for tool in ("journalctl", "apt-get", "find"):
            (self.bin / tool).write_text("#!/bin/bash\n")
        for tool in self.bin.iterdir():
            tool.chmod(0o755)
        self.assertEqual(self.run_script(HOST / "vps-self-optimize.sh").returncode, 0)
        steps = log()
        held = [s.split()[3] for s in steps if s.startswith("create")]
        self.assertEqual(sorted(held), ["a2", "a3", "d1", "s1", "s2"])
        prune = steps.index("image prune -a --filter until=72h -f")
        self.assertTrue(all(steps.index(s) < prune for s in steps if s.startswith("create")))
        self.assertEqual([s for s in steps if s.startswith("tag")], [f"tag s2 {site}:two"])
        self.assertGreater(steps.index("rm -v " + " ".join(f"held-{i}" for i in held)), prune)

    def test_a_release_keeps_itself_and_the_one_before(self):
        repo, name = self.tmp / "repo", "ghcr.io/parhambeik/portfolio-backend"
        (repo / "portfolio-saas/scripts").mkdir(parents=True)
        (repo / "portfolio-saas/scripts/deploy.sh").write_text("")
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test"]
        for step in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"], ["update-ref", "refs/remotes/origin/main", "HEAD"]):
            subprocess.run(git + step, check=True)
        sha = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        (repo / ".release").write_text("before\n")
        script = self.tmp / "app-release"
        script.write_text((HOST / "app-release").read_text().replace("/opt/apps/portfolio-repo", str(repo)))
        # A roll back: this release and the one before it are the two oldest images.
        log = self.images([(f"2026-12-0{day}", name, tag, tag) for day, tag in
                           enumerate((sha, "before", "old", "newer", "newest"), 1)] + [("2026-12-09", name, "latest", "l")])
        (self.bin / "docker").chmod(0o755)
        result = self.run_script(script, "portfolio", sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([s for s in log() if s.startswith("rmi")], [f"rmi {name}:old"])

    def test_drift_check_sees_a_changed_file_and_hides_its_content(self):
        folder = self.tmp / "host"
        shutil.copytree(HOST, folder)
        live = self.tmp / "live.sh"
        shutil.copy(HOST / "vps-backup.sh", live)
        live.chmod(0o755)
        (folder / "files.txt").write_text(f"vps-backup.sh {live} 755\n")
        self.assertEqual(self.run_script(folder / "check_drift.sh", DRIFT_SSH="bash -c").returncode, 0)
        live.write_text(live.read_text() + "PASSWORD=hunter2\n")
        result = self.run_script(folder / "check_drift.sh", DRIFT_SSH="bash -c")
        self.assertEqual((result.returncode, result.stdout), (1, f"DIFFERS  {live}\n"))
        self.assertIn("hunter2", self.run_script(folder / "check_drift.sh", "--diff", DRIFT_SSH="bash -c").stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
