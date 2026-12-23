"""Sending one sign-in code by SMS. The only file that knows a provider exists.

A sender has one method, `send_code(number, sms_code)`, and raises `SmsError`
when the message was not accepted. To change provider, add a class here and a
name in `SENDERS`; nothing else in the app changes.

A code, a phone number or the provider key must never reach a log. Errors
therefore carry only a short reason, never the provider's text or the request.
"""
import os
import tempfile
from pathlib import Path

import requests
from django.conf import settings


class SmsError(Exception):
    """The message was not accepted. `str()` is safe to log."""


class PretendSender:
    """Development and tests: writes the message to a private file, sends nothing."""

    @staticmethod
    def path() -> Path:
        return Path(settings.SMS_PRETEND_FILE or Path(tempfile.gettempdir()) / "pretend-sms.txt")

    @staticmethod
    def ready() -> bool:
        # On a live site it would leave every member waiting for a message, and
        # leave working codes in a file.
        return settings.ENVIRONMENT != "production"

    def send_code(self, number: str, sms_code: str) -> None:
        with open(os.open(self.path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as out:
            out.write(f"{number} {sms_code}\n")


class KavenegarSender:
    """Kavenegar's code-sending call, `verify/lookup` (https://kavenegar.com/rest.html#sms-Lookup).

    The text lives in the provider's panel as an approved template containing
    `%token`; we send only the template's name and the code. The provider takes
    its key inside the URL path, so a `requests` exception quotes the key: never
    log one, and never chain one (`from None`).
    """

    URL = "https://api.kavenegar.com/v1/{key}/verify/lookup.json"

    @staticmethod
    def ready() -> bool:
        return bool(settings.KAVENEGAR_API_KEY and settings.KAVENEGAR_TEMPLATE)

    def send_code(self, number: str, sms_code: str) -> None:
        try:
            # A form body, as the provider's own client does: the documented
            # query-string form would put the code in every proxy's access log.
            response = requests.post(
                self.URL.format(key=settings.KAVENEGAR_API_KEY),
                data={
                    "receptor": "0" + number.removeprefix("+98"),
                    "token": sms_code,
                    "template": settings.KAVENEGAR_TEMPLATE,
                },
                timeout=8,
            )
        except requests.RequestException as exc:
            raise SmsError(f"unreachable ({type(exc).__name__})") from None
        try:
            status = int(response.json()["return"]["status"])
        except (ValueError, KeyError, TypeError):
            status = response.status_code
        # 418 no credit, 424 template missing or not approved, 426 the account
        # lacks the "advanced service", 403 wrong key.
        if response.status_code != 200 or status != 200:
            raise SmsError(f"refused (status {status})")


SENDERS = {"pretend": PretendSender, "kavenegar": KavenegarSender}


def sender():
    """The configured sender, or None when there is none that can work."""
    chosen = SENDERS.get(settings.SMS_SENDER)
    return chosen() if chosen and chosen.ready() else None
