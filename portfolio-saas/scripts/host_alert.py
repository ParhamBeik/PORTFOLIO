#!/usr/bin/env python3
"""Send one operator alert from the VPS host, through the app's own channels.

The host cron scripts (ops_check.sh, watchdog_prices.sh) run outside every
container, exactly when the app may be down, so they cannot call
`config.observability.notify`. They used to have no working channel at all:
ops_check.sh read ALERT_WEBHOOK_URL from cron's empty environment and the
watchdog only wrote a log line, so a 3am worker restart reached nobody.

This reads the same ALERT_* keys from the production env file (an exported
variable wins, for tests and manual runs), posts to the webhook and the
Telegram-compatible bot exactly as `notify()` does, emails ALERT_EMAIL_TO through
the same EMAIL_* relay the app uses, and pushes the same record
shape onto the console's "Recent alerts" list with redis-cli inside the redis
container. Every step is best-effort and independent: one failing channel must
not suppress another, and nothing here may fail the calling script.

Stdlib only -- it runs on the bare host.

Usage: host_alert.py --env-file F --compose-file F EVENT DETAIL
Try the channels: ... test-alert "hello" (never held back as a repeat)
"""
import argparse
import hashlib
import json
import os
import re
import smtplib
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage

KEYS = ("ALERT_WEBHOOK_URL", "ALERT_TELEGRAM_BOT_TOKEN", "ALERT_TELEGRAM_CHAT_ID", "ALERT_TELEGRAM_API_BASE")
EMAIL_KEYS = (
    "ALERT_EMAIL_TO", "EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD",
    "EMAIL_USE_TLS", "EMAIL_USE_SSL", "DEFAULT_FROM_EMAIL",
)
# The same problem is emailed once a day, not on every hourly check. A new
# problem is a new email at once.
EMAIL_REPEAT_SECONDS = 24 * 3600
STATE_DIR = "/var/lib/portfolio-host-alert"
# Mirrors config/observability.py: RECENT_ALERTS_KEY, RECENT_ALERTS_MAX, and the
# cache instance's DB (REDIS_URL redis://redis:6379/1 in docker-compose.prod.yml).
RECENT_ALERTS_KEY = "ops:recent_alerts"
RECENT_ALERTS_MAX = 50
REDIS_DB = "1"
DEFAULT_API_BASE = "https://tapi.bale.ai"
# Titles a person reads on a phone. Mirrors config.observability.ALERT_TEXT for
# the events only the host raises; anything else falls back to its name.
TITLES = {
    "host-ops-check": "Server check failed",
    "backup-failed": "Nightly backup FAILED",
    "export-failed": "Monthly export did not finish",
    "test-alert": "Test: server alerts can reach you",
    "price-watchdog-restart": "Prices froze; workers restarted automatically",
    "price-watchdog-restart-failed": "Prices froze; automatic restart FAILED",
}


def format_text(event, detail):
    """(title, body). ops_check joins its failures with ';' -- one bullet each."""
    title = TITLES.get(event, event.replace("-", " ").capitalize())
    parts = [part.strip() for part in detail.split(";") if part.strip()]
    body = "\n".join(f"• {part}" for part in parts) if len(parts) > 1 else detail
    return title, body


def read_env_file(path):
    """KEY=value lines, value verbatim after the first '=' (URLs carry '=')."""
    values = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                values[key.strip()] = value
    except OSError:
        pass
    return values


def alert_config(env_file, environ=None):
    environ = os.environ if environ is None else environ
    from_file = read_env_file(env_file)
    return {key: environ.get(key) or from_file.get(key, "") for key in KEYS + EMAIL_KEYS}


def _post_json(url, body):
    request = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        if response.status >= 400:
            raise OSError(f"HTTP {response.status}")


def email_missing(config):
    """The names still to fill in before email can work; [] when it is ready."""
    placeholders = {"", "localhost", "127.0.0.1", "replace-with-smtp-host"}
    missing = [key for key in ("ALERT_EMAIL_TO", "DEFAULT_FROM_EMAIL") if not config.get(key)]
    if config.get("EMAIL_HOST", "") in placeholders:
        missing.append("EMAIL_HOST")
    if config.get("EMAIL_HOST_USER") and not config.get("EMAIL_HOST_PASSWORD"):
        missing.append("EMAIL_HOST_PASSWORD")
    return missing


def _repeat_marker(event, detail):
    """One file per problem. Numbers are dropped: disk at 88% then 89% is one problem."""
    identity = f"{event}:{re.sub('[0-9]+', '#', detail)}"
    name = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return os.path.join(os.environ.get("HOST_ALERT_STATE_DIR", STATE_DIR), name)


def _emailed_recently(marker):
    try:
        return time.time() - os.path.getmtime(marker) < EMAIL_REPEAT_SECONDS
    except OSError:
        return False


def _remember(marker):
    try:
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w", encoding="utf-8"):
            pass
    except OSError as exc:
        # Better a repeated email than none.
        print(f"host_alert: cannot remember what was sent: {type(exc).__name__}", file=sys.stderr)


def _send_email(config, event, details):
    title, body = format_text(event, details.get("detail", ""))
    message = EmailMessage()
    message["Subject"] = f"[server] {title}"
    message["From"] = config["DEFAULT_FROM_EMAIL"]
    message["To"] = config["ALERT_EMAIL_TO"]
    message.set_content(
        f"{body}\n\nServer: {details.get('host', '')}\n"
        f"Time: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n"
        "The same problem is emailed at most once a day.\n"
    )
    host = config["EMAIL_HOST"]
    context = ssl.create_default_context()
    # Same meaning as Django's settings: SSL wins over TLS, TLS is the default.
    use_ssl = config.get("EMAIL_USE_SSL") == "1"
    port = int(config.get("EMAIL_PORT") or 587)
    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    with server:
        if not use_ssl and (config.get("EMAIL_USE_TLS") or "1") == "1":
            server.starttls(context=context)
        if config.get("EMAIL_HOST_USER"):
            server.login(config["EMAIL_HOST_USER"], config["EMAIL_HOST_PASSWORD"])
        server.send_message(message)


def send(config, event, details):
    """Returns (delivered, configured). Never raises."""
    delivered = False
    url = config["ALERT_WEBHOOK_URL"]
    token, chat_id = config["ALERT_TELEGRAM_BOT_TOKEN"], config["ALERT_TELEGRAM_CHAT_ID"]
    if url:
        try:
            _post_json(url, {"event": event, "request_id": "host", "details": details})
            delivered = True
        except Exception as exc:
            print(f"host_alert: webhook failed for {event}: {type(exc).__name__}", file=sys.stderr)
    if token and chat_id:
        base = (config["ALERT_TELEGRAM_API_BASE"] or DEFAULT_API_BASE).rstrip("/")
        title, body = format_text(event, details.get("detail", ""))
        try:
            _post_json(
                f"{base}/bot{token}/sendMessage",
                {"chat_id": chat_id, "text": f"🔴 {title}\n{body}"[:4096], "disable_web_page_preview": True},
            )
            delivered = True
        except Exception as exc:
            # The exception text can carry the URL, and the URL carries the token.
            print(f"host_alert: telegram failed for {event}: {type(exc).__name__}", file=sys.stderr)
    email_ready = not email_missing(config)
    if email_ready:
        marker = _repeat_marker(event, details.get("detail", ""))
        if event != "test-alert" and _emailed_recently(marker):
            print(f"host_alert: {event} already emailed in the last day")
            delivered = True
        else:
            try:
                _send_email(config, event, details)
                _remember(marker)
                delivered = True
            except Exception as exc:
                # A login error can quote the account, so print the type and code only.
                code = getattr(exc, "smtp_code", "")
                print(f"host_alert: email failed for {event}: {type(exc).__name__} {code}".rstrip(), file=sys.stderr)
    return delivered, bool(url or (token and chat_id) or email_ready)


def record(compose_file, env_file, event, details, delivered, run=subprocess.run):
    entry = json.dumps(
        {
            "at": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "source": "host",
            "delivered": delivered,
            "route": "now",
            "title": format_text(event, details.get("detail", ""))[0],
            "text": details.get("detail", "")[:300],
            "details": json.dumps(details, sort_keys=True, ensure_ascii=False)[:500],
        },
        ensure_ascii=False,
    )
    base = ["docker", "compose", "-f", compose_file, "--env-file", env_file, "exec", "-T", "redis", "redis-cli", "-n", REDIS_DB]
    try:
        run(base + ["-x", "LPUSH", RECENT_ALERTS_KEY], input=entry.encode("utf-8"), timeout=15, check=True, capture_output=True)
        run(base + ["LTRIM", RECENT_ALERTS_KEY, "0", str(RECENT_ALERTS_MAX - 1)], timeout=15, check=True, capture_output=True)
        return True
    except Exception as exc:
        print(f"host_alert: could not record {event} for the console: {type(exc).__name__}", file=sys.stderr)
        return False


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--compose-file", required=True)
    parser.add_argument("event")
    parser.add_argument("detail")
    args = parser.parse_args(argv)
    details = {"host": socket.gethostname(), "detail": args.detail}
    config = alert_config(args.env_file)
    if missing := email_missing(config):
        print(f"host_alert: email is off, still to fill in: {', '.join(missing)}", file=sys.stderr)
    delivered, configured = send(config, args.event, details)
    record(args.compose_file, args.env_file, args.event, details, delivered)
    state = "delivered" if delivered else ("undelivered" if configured else "undelivered (no channel configured)")
    print(f"host_alert: {args.event} {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
