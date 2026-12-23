"""Phone numbers and one-time codes: the rules, with no web framework in them.

`request_code` sends a code, `check_code` spends it. Both raise `PhoneError`,
whose `reason` the browser turns into words. Everything here lives in the shared
cache and expires by itself, so there is no table to clean up:

* a code is stored only as a keyed hash, for CODE_SECONDS;
* it works once, for one purpose, and dies after MAX_TRIES wrong guesses;
* a number gets one code a minute, a few an hour and a few more a day, and the
  whole site has a daily ceiling because every message costs money.

No answer from here depends on whether a number belongs to a member: neither
function looks at the user table.
"""
import hashlib
import logging
import re
import secrets
import time

from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import constant_time_compare, salted_hmac

from .sms import SmsError, sender

logger = logging.getLogger(__name__)

CODE_DIGITS = 6
CODE_SECONDS = 180
RESEND_SECONDS = 60
MAX_TRIES = 5
HOUR, DAY = 3600, 86400

SIGN_IN = "sign-in"

_DIGITS = {ord(c): str(i % 10) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩")}
# What people and contact apps put between digits, plus the invisible marks that
# come along when a number is copied out of right-to-left text.
_FILLER = re.compile(r"[\s\-().\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_MOBILE = re.compile(r"(?:(?:\+|00)?98)?0?(9[0-9]{9})")


class PhoneError(Exception):
    """A refusal the member can act on."""

    MESSAGES = {
        "phone_invalid": "Enter a valid Iranian mobile number.",
        "phone_wait": "Wait a moment before asking for another code.",
        "phone_too_many_codes": "Too many codes for this number. Try again later.",
        "sms_busy": "We cannot send more codes today. Try again tomorrow.",
        "sms_failed": "The code could not be sent. Please try again.",
        "code_wrong": "That code is not right.",
        "code_expired": "This code has expired. Ask for a new one.",
        "code_too_many_tries": "Too many wrong codes. Ask for a new one.",
    }
    STATUS = {"phone_wait": 429, "phone_too_many_codes": 429, "sms_busy": 503, "sms_failed": 503}

    def __init__(self, reason: str, retry_after: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after
        self.message = self.MESSAGES[reason]
        self.status = self.STATUS.get(reason, 400)


def enabled() -> bool:
    """Switched on, and able to send. Either one missing hides the whole feature."""
    return settings.PHONE_SIGN_IN_ENABLED and sender() is not None


def plain_digits(value) -> str:
    return _FILLER.sub("", str(value or "").translate(_DIGITS))


def normalize(value) -> str:
    """The one stored form, `+989121234567`, from any way people write it."""
    match = _MOBILE.fullmatch(plain_digits(value)) if isinstance(value, str) else None
    if match is None:
        raise PhoneError("phone_invalid")
    return f"+98{match[1]}"


def _key(kind: str, *parts: str) -> str:
    # Hashed so the cache never holds a raw number.
    return f"phone:{kind}:" + hashlib.sha256("|".join(parts).encode()).hexdigest()


def _count(key: str, seconds: int) -> int:
    """Add one to a counter that ends `seconds` after its first use."""
    if cache.add(key, 1, seconds):
        return 1
    try:
        return cache.incr(key)
    except ValueError:  # expired between the two calls
        cache.add(key, 1, seconds)
        return 1


def _hash(purpose: str, number: str, sms_code: str) -> str:
    # Keyed with SECRET_KEY: a bare hash of six digits is reversed in a second.
    return salted_hmac("accounts.phone", f"{purpose}|{number}|{sms_code}", algorithm="sha256").hexdigest()


def request_code(number: str, purpose: str = SIGN_IN) -> dict:
    """Send a fresh code for one purpose; it replaces the previous one."""
    wait_key = _key("wait", purpose, number)
    now = time.time()
    if not cache.add(wait_key, now + RESEND_SECONDS, RESEND_SECONDS):
        left = (cache.get(wait_key) or now) - now
        raise PhoneError("phone_wait", retry_after=max(1, round(left)))
    if (
        _count(_key("hour", number), HOUR) > settings.PHONE_CODES_PER_HOUR
        or _count(_key("day", number), DAY) > settings.PHONE_CODES_PER_DAY
    ):
        raise PhoneError("phone_too_many_codes")
    if _count(_key("site"), DAY) > settings.PHONE_CODES_SITE_PER_DAY:
        logger.error("phone code: the site's daily limit is reached; no code sent")
        raise PhoneError("sms_busy")

    sms_code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
    try:
        gateway = sender()
        if gateway is None:
            raise SmsError("no sender configured")
        gateway.send_code(number, sms_code)
    except SmsError as exc:
        logger.error("phone code: not sent, %s", exc)
        cache.delete(wait_key)  # our fault, so the member may press again at once
        raise PhoneError("sms_failed") from None
    key = _key("code", purpose, number)
    cache.set(f"{key}:tries", 0, CODE_SECONDS)
    cache.set(key, _hash(purpose, number, sms_code), CODE_SECONDS)
    return {"resend_in": RESEND_SECONDS, "expires_in": CODE_SECONDS}


def check_code(number: str, sms_code, purpose: str = SIGN_IN) -> None:
    """Spend a code. Returns only if it was right, live, and not used before."""
    key = _key("code", purpose, number)
    stored = cache.get(key)
    if stored is None:
        raise PhoneError("code_expired")
    try:
        # Counted before comparing, so parallel guesses cannot share one try.
        tries = cache.incr(f"{key}:tries")
    except ValueError:
        raise PhoneError("code_expired") from None
    right = tries <= MAX_TRIES and constant_time_compare(
        stored, _hash(purpose, number, plain_digits(sms_code))
    )
    if not right:
        if tries >= MAX_TRIES:
            cache.delete(key)
            raise PhoneError("code_too_many_tries")
        raise PhoneError("code_wrong")
    # delete() answers True to exactly one caller, which makes the code single-use
    # even when the same request arrives twice at once.
    if not cache.delete(key):
        raise PhoneError("code_expired")
