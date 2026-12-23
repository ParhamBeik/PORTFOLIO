"""Signing in with a phone code, and managing the number on an account.

Written to be copied: the rules are in `phone.py`, the provider in `sms.py`, and
this file only joins them to this app's users and sessions.

One flow serves sign-in and sign-up, so no answer says which one a number would
get. A code is always sent; whether the number is known, new, banned or already
on another account is said only after the code proves the person holds it.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from perf import usage

from . import phone
from .models import User
from .serializers import UserSerializer

logger = logging.getLogger(__name__)

CODE_SENT = "We sent a code to that number."


def refuse(reason: str, message: str, http_status: int = 400) -> Response:
    return Response({"detail": message, "reason": reason}, status=http_status)


def _field(request, name: str) -> str:
    value = request.data.get(name) if isinstance(request.data, dict) else None
    return value if isinstance(value, str) else ""


def link_purpose(user) -> str:
    return f"link:{user.pk}"


def delete_purpose(user) -> str:
    return f"delete:{user.pk}"


class PhoneView(APIView):
    """404 while the feature is off, and `PhoneError` turned into an answer."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "phone_code"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not phone.enabled():
            raise NotFound("Phone sign-in is not available.")

    def handle_exception(self, exc):
        if isinstance(exc, phone.PhoneError):
            return phone_error_response(exc)
        return super().handle_exception(exc)


def phone_error_response(exc: phone.PhoneError) -> Response:
    response = refuse(exc.reason, exc.message, exc.status)
    if exc.retry_after:
        response.data["retry_after"] = exc.retry_after
        response["Retry-After"] = str(exc.retry_after)
    return response


class PhoneCodeView(PhoneView):
    """Send a sign-in code to any mobile number, member or not."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        number = phone.normalize(_field(request, "phone"))
        return Response({"detail": CODE_SENT, **phone.request_code(number)})


def sign_up_open() -> bool:
    """Email sign-up also needs working mail; a phone sign-up does not."""
    from .views import disk_has_room

    return settings.REGISTRATION_OPEN and disk_has_room()


def _member_for(number: str) -> User | Response:
    """The account this proven number opens, made now if there is none."""
    user = User.objects.filter(phone=number).first()
    if user is not None:
        if not user.is_active:
            return refuse("account_closed", "This account is closed.", 403)
        return user
    if not sign_up_open():
        return refuse("signup_closed", "New memberships are currently closed.", 403)
    since = timezone.now() - timedelta(days=1)
    if User.objects.filter(date_joined__gte=since).count() >= settings.REGISTRATION_DAILY_CAP:
        return refuse("signup_daily_cap", "Sign-ups are full for today. Please try again tomorrow.", 429)
    try:
        with transaction.atomic():
            user = User.objects.create_phone_user(number)
    except IntegrityError:
        # Someone linked the number to their account in the same instant.
        return User.objects.get(phone=number)
    usage.count("signup")
    return user


class PhoneSignInView(PhoneView):
    """Exchange a code for a session. The answer is the same shape as `login/`."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "phone_check"

    def post(self, request):
        number = phone.normalize(_field(request, "phone"))
        phone.check_code(number, _field(request, "sms_code"))
        user = _member_for(number)
        if isinstance(user, Response):
            return user
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        return self.session(request, user)

    def session(self, request, user):
        from .views import _session_expires_at, _set_refresh_cookie, _tokens

        access, refresh = _tokens(user)
        return _set_refresh_cookie(
            Response({"access": access, "session_expires_at": _session_expires_at()}), request, refresh
        )


def _wrong_password(request) -> Response | None:
    if request.user.check_password(_field(request, "password")):
        return None
    return refuse("password_wrong", "Password is incorrect.")


class PhoneLinkCodeView(PhoneView):
    """Send a code to a number a signed-in member wants on their account.

    The number becomes a way in, so the password is asked for first: a borrowed
    unlocked laptop must not be enough to keep a permanent door open. A
    phone-only member has no password to ask for, so they cannot swap numbers
    here; an operator does it in the Django admin.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not request.user.has_email:
            return refuse("phone_only", "This number is the only way into the account.")
        number = phone.normalize(_field(request, "phone"))
        refusal = _wrong_password(request)
        if refusal:
            return refusal
        return Response({
            "detail": CODE_SENT, **phone.request_code(number, link_purpose(request.user)),
        })


class PhoneLinkView(PhoneView):
    """POST: put the proven number on this account. DELETE: take it off."""

    permission_classes = [IsAuthenticated]
    throttle_scope = "phone_check"

    def post(self, request):
        number = phone.normalize(_field(request, "phone"))
        phone.check_code(number, _field(request, "sms_code"), link_purpose(request.user))
        taken = refuse(
            "phone_taken", "This number already belongs to another account.", status.HTTP_409_CONFLICT
        )
        if User.objects.filter(phone=number).exclude(pk=request.user.pk).exists():
            return taken
        request.user.phone = number
        try:
            with transaction.atomic():
                request.user.save(update_fields=["phone"])
        except IntegrityError:
            return taken
        logger.info("phone added for uid=%s", request.user.pk)
        return Response(UserSerializer(request.user).data)

    def delete(self, request):
        if not request.user.has_email:
            return refuse("phone_only", "This number is the only way into the account.")
        refusal = _wrong_password(request)
        if refusal:
            return refusal
        request.user.phone = None
        request.user.save(update_fields=["phone"])
        logger.info("phone removed for uid=%s", request.user.pk)
        return Response(UserSerializer(request.user).data)


class PhoneDeleteCodeView(PhoneView):
    """The code a phone-only member confirms account deletion with (see `MeView`)."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.has_email or not user.phone:
            return refuse("password_needed", "Confirm with your password instead.")
        return Response({"detail": CODE_SENT, **phone.request_code(user.phone, delete_purpose(user))})
