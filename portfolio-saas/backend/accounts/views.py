"""Authentication and account endpoints."""
import csv
from datetime import timedelta
import hashlib
import os
import io
import json
import logging
import time
import zipfile

from django.conf import settings
from django.core.cache import cache
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import csrf_protect
from rest_framework import generics, status
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from .permissions import IsRoleAdmin
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from config.mail import mail_is_deliverable
from perf import usage
from portfolio.models import (
    Account,
    Asset,
    CorporateActionDismissal,
    Holding,
    ImportBatch,
    LedgerEntry,
    Liability,
    Snapshot,
    WatchlistItem,
    Alert,
    AlertEvent,
)
from portfolio.optimization_models import OptimizationSnapshot
from research.models import ResearchRun

from . import demo, phone
from .models import User
from .phone_views import PhoneSignInView, delete_purpose, phone_error_response, sign_up_open
from .serializers import (
    AdminUserSerializer,
    ChangePasswordSerializer,
    PasswordAwareTokenRefreshSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RegisterSerializer,
    UserSerializer,
)

logger = logging.getLogger(__name__)
RESET_TOKEN = PasswordResetTokenGenerator()
RESET_ACCEPTED = "If an account exists for that email, a reset link has been sent."
RESET_INVALID = "This reset link is invalid or has expired."


class EmailConfirmTokenGenerator(PasswordResetTokenGenerator):
    """Single-use: confirming changes `email_confirmed_at`, which is in the hash."""

    key_salt = "accounts.views.EmailConfirmTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{user.email}{user.email_confirmed_at}{timestamp}"


CONFIRM_TOKEN = EmailConfirmTokenGenerator()
CONFIRM_SENT = "Check your inbox: we sent a link to confirm your email address."
CONFIRM_INVALID = "This confirmation link is invalid or has expired."
EMAIL_UNCONFIRMED = "Confirm your email address first. Open the link we sent to your inbox."
SIGNUP_FULL = "Sign-ups are full for today. Please try again tomorrow."


REFRESH_COOKIE = "ps_refresh"

# How long a just-rotated refresh token keeps replaying its own response. Long
# enough to cover a lost round trip, short enough that a stolen token is still
# effectively single-use. See CookieTokenRefreshView.post.
ROTATION_GRACE_SECONDS = 30
# How long one request may hold the rotation for a token, and how long another
# will wait for its answer. Both are bounded so a dead request cannot wedge a
# session and a waiting one cannot occupy a worker.
ROTATION_LOCK_SECONDS = 5
ROTATION_WAIT_SECONDS = 3.0


def _tokens(user: User) -> tuple[str, str]:
    refresh = RefreshToken.for_user(user)
    return str(refresh.access_token), str(refresh)


def _session_expires_at() -> str:
    return (timezone.now() + settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"]).isoformat()


def _revoke_all(user: User) -> None:
    """Blacklist every refresh token this user still holds, in one round trip.

    Two bounds, both of which the previous per-token `get_or_create` loop
    lacked. Refresh rotation writes an `OutstandingToken` row on every refresh,
    so a year-old account has thousands: the loop issued a SELECT and an INSERT
    for each, inside the request that changes a password or deletes an account.

    Already-expired tokens are skipped because blacklisting them buys nothing --
    `RefreshToken()` rejects them on expiry before the blacklist is consulted --
    and `prune_expired_refresh_tokens` deletes them nightly anyway.
    """
    live = OutstandingToken.objects.filter(user=user, expires_at__gte=timezone.now())
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token=token) for token in live],
        ignore_conflicts=True,
    )


def _set_refresh_cookie(response, request, refresh: str):
    get_token(request)
    response.set_cookie(
        REFRESH_COOKIE,
        refresh,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        secure=getattr(settings, "JWT_COOKIE_SECURE", not settings.DEBUG),
        httponly=True,
        samesite="Strict",
        path="/api/",
    )
    return response


LOGIN_LOCKED = (
    "Too many failed sign-ins for this address. Try again in 15 minutes, "
    "or reset your password."
)


def _login_fail_key(email: str) -> str:
    # Hashed so the cache never holds a raw address; normalized so Case@x and
    # case@x share one counter, exactly as they share one account.
    ident = User.objects.normalize_email(email or "")
    return "login-fail:" + hashlib.sha256(ident.encode()).hexdigest()


def clear_login_failures(email: str) -> None:
    cache.delete(_login_fail_key(email))


class ConfirmedTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Sign-in, plus a per-address lock against slow guessing.

    The `login` throttle counts per IP, so guesses spread over many IPs at one
    address never trip it. This counts failures per address instead: after
    LOGIN_LOCK_FAILURES wrong passwords the address refuses every attempt, a
    right one included, for LOGIN_LOCK_SECONDS. The lock is short on purpose --
    an attacker can trigger it for someone else -- and password reset still
    works, and clears it. It applies to addresses with no account too, so the
    lock itself says nothing about who is a member.
    """

    def validate(self, attrs):
        key = _login_fail_key(attrs.get(self.username_field, ""))
        if (cache.get(key) or 0) >= settings.LOGIN_LOCK_FAILURES:
            raise AuthenticationFailed({"detail": LOGIN_LOCKED, "reason": "login_locked"})
        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            # add() starts the window on the first failure; incr() never
            # extends it, so the lock ends LOGIN_LOCK_SECONDS after it began.
            if not cache.add(key, 1, settings.LOGIN_LOCK_SECONDS):
                try:
                    cache.incr(key)
                except ValueError:  # expired between add and incr
                    cache.add(key, 1, settings.LOGIN_LOCK_SECONDS)
            raise
        cache.delete(key)
        if self.user.email_confirmed_at is None:
            raise AuthenticationFailed({"detail": EMAIL_UNCONFIRMED, "reason": "email_unconfirmed"})
        return data


class CookieTokenObtainPairView(TokenObtainPairView):
    serializer_class = ConfirmedTokenObtainPairSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        # JWT login never fires Django's user_logged_in, so last_login stays
        # null and Ops "People and books" prints an em dash. Stamp only here;
        # cookie refresh is not a new sign-in.
        ident = request.data.get(User.USERNAME_FIELD)
        if ident:
            User.objects.filter(
                **{User.USERNAME_FIELD: User.objects.normalize_email(ident)}
            ).update(last_login=timezone.now())
        refresh = response.data.pop("refresh")
        response.data["session_expires_at"] = _session_expires_at()
        return _set_refresh_cookie(response, request, refresh)


class MobileOriginMixin:
    """Do not return a refresh token to JavaScript on the ordinary web origin."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.headers.get("Origin") not in settings.MOBILE_CORS_ALLOWED_ORIGINS:
            raise PermissionDenied("Mobile origin required.")


class MobileTokenObtainPairView(MobileOriginMixin, TokenObtainPairView):
    serializer_class = ConfirmedTokenObtainPairSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        user_id = RefreshToken(response.data["refresh"])[settings.SIMPLE_JWT["USER_ID_CLAIM"]]
        user = User.objects.get(pk=user_id)
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        response.data["user"] = UserSerializer(user).data
        response.data["session_expires_at"] = _session_expires_at()
        return response


class MobilePhoneSignInView(MobileOriginMixin, PhoneSignInView):
    def session(self, request, user):
        access, refresh = _tokens(user)
        return Response({
            "access": access,
            "refresh": refresh,
            "user": UserSerializer(user).data,
            "session_expires_at": _session_expires_at(),
        })


def _rotation_replay_key(refresh: str) -> str:
    """Cache key for the response a given refresh token already produced.

    Keyed on a hash of the token string rather than its `jti` so a token that is
    already blacklisted -- the whole case this exists for -- needs no decoding.
    """
    return f"jwt-rotation-replay:{hashlib.sha256(refresh.encode()).hexdigest()}"


def _await_replay(key: str, wait: float = ROTATION_WAIT_SECONDS):
    """Poll for the rotation another request is currently performing.

    The replay cache alone only covers a response that was *lost* -- it is
    written after the rotation completes, so two genuinely simultaneous
    refreshes (two tabs restoring at once) both miss it and one still loses.
    The loser waits here for the winner's answer instead of failing.
    """
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        cached = cache.get(key)
        if cached:
            return cached
        time.sleep(0.05)
    return None


def _replayable(payload: dict) -> bool:
    """True if the cached rotation is still safe to hand out again.

    A grace entry outlives a `logout-all` / password change by up to
    ROTATION_GRACE_SECONDS, and replaying it then would mint a fresh 30-minute
    access token for a session the user just revoked. The successor refresh is
    blacklisted by that revocation, so checking it closes the window.
    """
    successor = payload.get("refresh")
    if not successor:
        return False
    try:
        jti = RefreshToken(successor, verify=False).payload.get("jti")
    except TokenError:
        return False
    return not BlacklistedToken.objects.filter(token__jti=jti).exists()


def _rotate_refresh(refresh: str) -> dict:
    """Share rotation and lost-response replay across cookie and mobile clients."""
    key = _rotation_replay_key(refresh)
    cached = cache.get(key)
    if cached is None and not cache.add(f"{key}:lock", 1, ROTATION_LOCK_SECONDS):
        cached = _await_replay(key)
    if cached and _replayable(cached):
        return dict(cached)
    serializer = PasswordAwareTokenRefreshSerializer(data={"refresh": refresh})
    try:
        serializer.is_valid(raise_exception=True)
    except AuthenticationFailed:
        # Another request may have rotated this token after we stopped waiting
        # for it. The session is alive then, and must not be reported as ended.
        cached = cache.get(key)
        if cached and _replayable(cached):
            return dict(cached)
        raise
    payload = dict(serializer.validated_data)
    payload["refresh"] = payload.get("refresh", refresh)
    payload["session_expires_at"] = _session_expires_at()
    if payload["refresh"] != refresh:
        cache.set(key, payload, ROTATION_GRACE_SECONDS)
    return payload


@method_decorator(csrf_protect, name="dispatch")
class CookieTokenRefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    # Own bucket, not the shared anon one: see the "session" rate in settings.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "session"

    def post(self, request):
        """Exchange the refresh cookie for an access token, rotating the cookie.

        Rotation is single-use (`BLACKLIST_AFTER_ROTATION`), which makes the
        exchange fatal if the *response* is lost: the server has already burned
        the old token, so a browser that never committed the `Set-Cookie` is
        signed out on its next request. That is not a theoretical race -- the
        session restore fires on every page load, and clicking a nav link inside
        its round trip cancels it. Reproduced in four navigations.

        So the exchange is made idempotent for a short window: the response a
        token produced is cached under that token, and presenting it again
        inside ROTATION_GRACE_SECONDS replays the same answer instead of
        failing. Beyond the window the token is single-use again, which is the
        property rotation is for.
        """
        refresh = request.COOKIES.get(REFRESH_COOKIE)
        if not refresh:
            return Response({"detail": "Refresh session is missing."}, status=401)

        try:
            payload = _rotate_refresh(refresh)
        except AuthenticationFailed:
            # Said explicitly: with no authenticator DRF renders this as 403,
            # which the browser cannot tell from a CSRF refusal, so it kept
            # waiting for an ended session on every visit. The cookie is left
            # alone, since a parallel request may just have replaced it.
            return Response({"detail": "Refresh session is invalid."}, status=401)
        rotated = payload.pop("refresh")
        return _set_refresh_cookie(Response(payload), request, rotated)


class MobileTokenRefreshView(MobileOriginMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    # Own bucket, not the shared anon one: see the "session" rate in settings.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "session"

    def post(self, request):
        refresh = request.data.get("refresh")
        if not isinstance(refresh, str) or not refresh:
            return Response({"detail": "Refresh session is missing."}, status=401)
        try:
            return Response(_rotate_refresh(refresh))
        except AuthenticationFailed:
            return Response({"detail": "Refresh session is invalid."}, status=401)


class CsrfView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    # Own bucket, not the shared anon one: see the "session" rate in settings.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "session"

    def get(self, request):
        return Response({"csrf_token": get_token(request)})


def _clear_refresh_cookie(response):
    response.delete_cookie(REFRESH_COOKIE, path="/api/", samesite="Strict")
    return response


@method_decorator(csrf_protect, name="dispatch")
class LogoutView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        refresh = request.COOKIES.get(REFRESH_COOKIE)
        if refresh:
            try:
                RefreshToken(refresh).blacklist()
            except TokenError:
                pass
        return _clear_refresh_cookie(Response(status=204))


class MobileLogoutView(MobileOriginMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        refresh = request.data.get("refresh")
        if isinstance(refresh, str) and refresh:
            try:
                RefreshToken(refresh).blacklist()
            except TokenError:
                pass
        return Response(status=204)


@method_decorator(csrf_protect, name="dispatch")
class LogoutAllView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        _revoke_all(request.user)
        return _clear_refresh_cookie(Response(status=204))


class MobileLogoutAllView(MobileOriginMixin, APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        _revoke_all(request.user)
        return Response(status=204)


def disk_has_room():
    """False once the shared disk is down to SIGNUP_MIN_FREE_GB.

    New members are the one growth we can refuse without hurting anyone who
    is already here, so sign-up closes first and existing members keep
    working. One statvfs call, no socket: safe on the public status route.
    An unreadable disk keeps sign-up open; the disk alert covers that case.
    """
    try:
        stat = os.statvfs(getattr(settings, "DISK_USAGE_PATH", "/"))
    except OSError:
        return True
    return stat.f_bavail * stat.f_frsize >= settings.SIGNUP_MIN_FREE_GB * 1024**3


def signup_open():
    return mail_is_deliverable() and sign_up_open()


class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "register"

    def create(self, request, *args, **kwargs):
        # Confirmation is mandatory, so a relay that cannot send closes sign-up
        # rather than creating members who can never get in.
        if not signup_open():
            return Response(
                {"detail": "New memberships are currently closed."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if isinstance(request.data, dict) and request.data.get("website"):
            # Honeypot: the field is hidden from people, so only a form-filling
            # bot sends it. Answer exactly like a real sign-up and create nothing.
            logger.info("register: honeypot filled; nothing created")
            return Response({"detail": CONFIRM_SENT}, status=status.HTTP_202_ACCEPTED)
        since = timezone.now() - timedelta(days=1)
        if User.objects.filter(date_joined__gte=since).count() >= settings.REGISTRATION_DAILY_CAP:
            return Response(
                {"detail": SIGNUP_FULL, "reason": "signup_daily_cap"},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        _send_confirm_mail_safely(user)
        # No tokens: the member signs in once the address is confirmed.
        return Response(
            {"detail": CONFIRM_SENT, "email": user.email}, status=status.HTTP_202_ACCEPTED
        )


class MobileRegisterView(MobileOriginMixin, RegisterView):
    """Same answer as the web: confirm by email, then sign in."""


class RegistrationStatusView(APIView):
    """What the signed-out card may offer, answered before it renders.

    Two flags, both server-owned. `self_service_reset` is here rather than on
    its own endpoint because this is already the one request the sign-in card
    makes before painting, and a second round trip to decide whether to draw a
    link is a round trip for nothing.

    Deliberately configuration-only (`config.mail`): this route is public and
    unauthenticated, so it must not open a socket to a relay.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            # Open when at least one way in works. The email form asks the second.
            "registration_open": signup_open() or (phone.enabled() and sign_up_open()),
            "email_sign_up_open": signup_open(),
            "self_service_reset": mail_is_deliverable(),
            "contact_email": settings.CONTACT_EMAIL,
            "demo_open": demo.demo_user() is not None,
            "phone_sign_in": phone.enabled(),
            "phone_sign_up_open": phone.enabled() and sign_up_open(),
        })


class DemoView(APIView):
    """Open the example portfolio: an access token for the demo user, and nothing else.

    No refresh token and no cookie, so it cannot disturb a member's own session
    in the same browser. `accounts.demo` decides what the token may read.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "demo"

    def post(self, request):
        user = demo.demo_user()
        if user is None:
            return Response({"detail": "The example portfolio is not available."}, status=404)
        return Response({"access": str(AccessToken.for_user(user))})


class MeView(APIView):
    def get(self, request):
        return Response(UserSerializer(request.user).data)

    def patch(self, request):
        serializer = UserSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @transaction.atomic
    def delete(self, request):
        if request.data.get("confirmation") != "DELETE":
            return Response(
                {"confirmation": ["Type DELETE to confirm."]}, status=400
            )
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not user.has_email and user.phone:
            # No password exists, so a fresh code to the number stands in for it.
            try:
                phone.check_code(user.phone, request.data.get("sms_code"), delete_purpose(user))
            except phone.PhoneError as exc:
                return phone_error_response(exc)
        elif not user.check_password(request.data.get("password", "")):
            return Response({"password": ["Password is incorrect."]}, status=400)
        _revoke_all(user)
        user.delete()
        return _clear_refresh_cookie(Response(status=204))


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        _revoke_all(user)
        access, refresh = _tokens(user)
        return _set_refresh_cookie(Response({
            "detail": "Password updated successfully.", "access": access,
        }), request, refresh)


class MobileChangePasswordView(MobileOriginMixin, ChangePasswordView):
    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        _revoke_all(user)
        access, refresh = _tokens(user)
        return Response({
            "detail": "Password updated successfully.",
            "access": access,
            "refresh": refresh,
            "session_expires_at": _session_expires_at(),
        })


def _user_from_uid(uid: str) -> User | None:
    try:
        pk = force_str(urlsafe_base64_decode(uid))
        return User.objects.select_for_update().get(pk=pk, is_active=True)
    except (ValueError, TypeError, OverflowError, UnicodeDecodeError, User.DoesNotExist):
        return None


def _reset_link(user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = RESET_TOKEN.make_token(user)
    return f"{settings.FRONTEND_PASSWORD_RESET_URL}?uid={uid}&token={token}"


def _send_reset_mail(user: User) -> None:
    link = _reset_link(user)
    send_mail(
        subject="Reset your Holdings password",
        message=(
            "Reset your Holdings password by opening this link. "
            "It expires in three days.\n\n"
            f"{link}\n\n"
            "If you did not ask for this, you can ignore the email."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def _confirm_link(user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = CONFIRM_TOKEN.make_token(user)
    return f"{settings.FRONTEND_VERIFICATION_URL}?uid={uid}&token={token}"


def _send_confirm_mail_safely(user: User) -> None:
    try:
        send_mail(
            subject="Confirm your Holdings email address",
            message=(
                "Welcome to Holdings. Confirm your email address by opening this link. "
                "It expires in three days.\n\n"
                f"{_confirm_link(user)}\n\n"
                "If you did not sign up, you can ignore this email; the account is "
                f"deleted after {settings.UNCONFIRMED_USER_DAYS} days."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )
    except Exception:
        # The member can ask for the link again from the sign-in screen.
        logger.exception("register: failed to send confirmation mail to uid=%s", user.pk)


class EmailConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    @transaction.atomic
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        uid, token = data.get("uid"), data.get("token")
        if not isinstance(uid, str) or not isinstance(token, str):
            return Response({"detail": CONFIRM_INVALID}, status=400)
        user = _user_from_uid(uid)
        if user is None:
            return Response({"detail": CONFIRM_INVALID}, status=400)
        if user.email_confirmed_at is not None:
            # A second click on the same link: already done, not an error.
            return Response({"detail": "Email confirmed. You can sign in now."})
        if not CONFIRM_TOKEN.check_token(user, token):
            return Response({"detail": CONFIRM_INVALID}, status=400)
        user.email_confirmed_at = timezone.now()
        user.save(update_fields=["email_confirmed_at"])
        usage.count("signup")
        return Response({"detail": "Email confirmed. You can sign in now."})


class EmailConfirmResendView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request):
        email = request.data.get("email") if isinstance(request.data, dict) else None
        if isinstance(email, str) and email.strip() and mail_is_deliverable():
            user = User.objects.filter(
                email=User.objects.normalize_email(email.strip()),
                is_active=True,
                email_confirmed_at__isnull=True,
            ).first()
            if user is not None:
                _send_confirm_mail_safely(user)
        # Identical for every address, or this endpoint enumerates accounts.
        return Response({"detail": "If that address is waiting for confirmation, we sent a new link."})


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = User.objects.normalize_email(serializer.validated_data["email"])
        user = User.objects.filter(email=email, is_active=True).first()
        if not mail_is_deliverable():
            # No relay, so there is nothing to attempt. The answer is unchanged
            # -- it must stay identical for every address either way, or this
            # endpoint enumerates accounts -- but skipping the send drops a
            # guaranteed EMAIL_TIMEOUT-second stall from a public route, and the
            # log line says "misconfigured" instead of a connection traceback.
            # `RegistrationStatusView` reports the same fact, so the UI hides
            # the link rather than promising mail nobody can send.
            logger.warning(
                "password-reset: mail is not deliverable; no send attempted "
                "(EMAIL_HOST=%r). Issue a link via admin/password-reset-link/.",
                settings.EMAIL_HOST,
            )
            return Response({"detail": RESET_ACCEPTED})
        if user is not None and user.has_email:
            try:
                _send_reset_mail(user)
            except Exception:
                logger.exception("password-reset: failed to send mail to uid=%s", user.pk)
        return Response({"detail": RESET_ACCEPTED})


class AdminPasswordResetLinkView(APIView):
    """Mint a reset link a superuser can hand over out of band.

    Password reset is a two-part system -- mint a token, deliver it -- and only
    delivery is broken here: there is no mail relay, so `PasswordResetRequestView`
    answers 200 and sends nothing, and a user who forgets their password has no
    route back into their own account. The token half works and is exercised by
    the existing confirm flow.

    So this exposes the working half. An operator reads the link and delivers it
    however they already reach that person; the user redeems it through the
    ordinary `password-reset/confirm/` endpoint. That turns "unrecoverable" into
    "recoverable with an operator in the loop", which is a support process rather
    than a dead end, and it needs no third-party account.

    **It grants no new power.** A Django superuser can already set another
    user's password outright. This is strictly weaker: the link is single-use,
    expires on the same schedule as an emailed one, and the operator never
    chooses or learns the password -- the user sets it themselves.

    Deliberately not a replacement for a mail relay: it does not scale past a
    handful of users and it puts an operator in every recovery. Configure a
    transactional-mail provider and self-service reset starts working with no
    change here.
    """

    permission_classes = [IsRoleAdmin]

    def post(self, request):
        email = request.data.get("email") if isinstance(request.data, dict) else None
        if not isinstance(email, str) or not email.strip():
            return Response({"detail": "email is required."}, status=400)
        normalized = User.objects.normalize_email(email.strip())
        user = User.objects.filter(email=normalized, is_active=True).first()
        if user is None or not user.has_email:
            # No enumeration concern here -- the caller is already staff and can
            # list every user -- so this says plainly what happened rather than
            # handing back a link-shaped answer for an address that has none.
            return Response({"detail": "No active user with that email."}, status=404)
        # Audited through the log rather than a model: `accounts` does not import
        # `marketdata`, and inverting that dependency to reach SystemLogEvent
        # would cost more than this line is worth. WARNING level so it stands out
        # in a stream that is otherwise INFO.
        logger.warning(
            "admin-password-reset-link issued by uid=%s for uid=%s",
            request.user.pk, user.pk,
        )
        return Response({
            "link": _reset_link(user),
            "expires_in_seconds": settings.PASSWORD_RESET_TIMEOUT,
            "detail": (
                "Single-use link. Deliver it to the account holder yourself; "
                "they set the password, you never see it."
            ),
        })


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset"

    @transaction.atomic
    def post(self, request):
        if not isinstance(request.data, dict):
            return Response({"detail": RESET_INVALID}, status=400)
        uid = request.data.get("uid") or ""
        token = request.data.get("token") or ""
        if not isinstance(uid, str) or not isinstance(token, str):
            return Response({"detail": RESET_INVALID}, status=400)
        # Lock before checking the token: a concurrent reset must see the new
        # password hash, which makes this single-use token invalid.
        user = _user_from_uid(uid)
        if user is None or not RESET_TOKEN.check_token(user, token):
            return Response({"detail": RESET_INVALID}, status=400)
        serializer = PasswordResetConfirmSerializer(
            data=request.data, context={"user": user}
        )
        serializer.is_valid(raise_exception=True)
        user.set_password(serializer.validated_data["new_password"])
        clear_login_failures(user.email)
        fields = ["password"]
        if user.email_confirmed_at is None:
            user.email_confirmed_at = timezone.now()
            fields.append("email_confirmed_at")
            usage.count("signup")
        user.save(update_fields=fields)
        _revoke_all(user)
        return Response({"detail": "Password updated. Sign in with the new password."})


def _csv_bytes(headers, rows) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return output.getvalue().encode()


def _model_csv(queryset) -> bytes:
    """Every stored column of a model, so a field added later is exported too.

    The hand-listed files above predate this and keep their columns; the tables
    added here were simply missing from the export, and listing their columns
    by hand is how they would drift out of it again. JSON columns are written
    as JSON text rather than Python reprs.
    """
    columns = [field.attname for field in queryset.model._meta.concrete_fields]

    def cell(value):
        return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value

    return _csv_bytes(
        columns,
        ([cell(value) for value in row] for row in queryset.order_by("pk").values_list(*columns)),
    )


class ExportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        accounts = Account.objects.filter(user=user)
        account_ids = list(accounts.values_list("id", flat=True))
        files = {
            "profile.csv": _csv_bytes(
                ["id", "email", "first_name", "last_name", "phone"],
                [[user.id, user.email if user.has_email else "", user.first_name,
                  user.last_name, user.phone or ""]],
            ),
            "accounts.csv": _csv_bytes(
                ["id", "name", "broker", "goal", "cash_balance_tomans", "ledger_complete"],
                accounts.values_list(
                    "id", "name", "broker", "goal", "cash_balance_tomans", "ledger_complete"
                ),
            ),
            "ledger.csv": _csv_bytes(
                ["id", "account_id", "kind", "asset_id", "quantity", "price_tomans", "amount_tomans", "timestamp", "source", "external_id", "removed_at"],
                (
                    (entry.id, entry.account_id, entry.kind, entry.asset_id,
                     entry.quantity, entry.price_tomans, entry.amount_tomans,
                     entry.timestamp, entry.source, entry.external_id, entry.removed_at)
                    for entry in LedgerEntry.all_objects.filter(account_id__in=account_ids)
                    .select_related("asset")
                ),
            ),
            "holdings.csv": _csv_bytes(
                ["id", "account_id", "asset_id", "quantity", "area_sqm", "mortgage_deduction_tomans"],
                (
                    (holding.id, holding.account_id, holding.asset_id,
                     holding.quantity, holding.area_sqm,
                     holding.mortgage_deduction_tomans)
                    for holding in Holding.objects.filter(account_id__in=account_ids)
                    .select_related("asset")
                ),
            ),
            "imports.csv": _csv_bytes(
                ["id", "account_id", "file_hash", "row_count", "created_at"],
                ImportBatch.objects.filter(account_id__in=account_ids).values_list(
                    "id", "account_id", "file_hash", "row_count", "created_at"
                ),
            ),
            # Everything else that belongs to this member. Properties are private
            # catalog rows: without them holdings.csv names an asset_id the
            # member has no other way to read.
            "liabilities.csv": _model_csv(Liability.objects.filter(account_id__in=account_ids)),
            "snapshots.csv": _model_csv(Snapshot.objects.filter(user=user)),
            "watchlist.csv": _model_csv(WatchlistItem.objects.filter(user=user)),
            "alerts.csv": _model_csv(Alert.objects.filter(user=user)),
            "alert_messages.csv": _model_csv(AlertEvent.objects.filter(user=user)),
            "properties.csv": _model_csv(Asset.objects.filter(owner=user)),
            "research_runs.csv": _model_csv(ResearchRun.objects.filter(user=user)),
            "corporate_action_dismissals.csv": _model_csv(
                CorporateActionDismissal.objects.filter(account_id__in=account_ids)
            ),
            "optimization_snapshots.csv": _model_csv(
                OptimizationSnapshot.objects.filter(account_id__in=account_ids)
            ),
        }
        manifest = {
            "format": "lattice-account-export-v1",
            "generated_at": timezone.now().isoformat(),
            "files": sorted(files),
        }
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            for name, content in files.items():
                archive.writestr(name, content)
        response = HttpResponse(output.getvalue(), content_type="application/zip")
        response["Content-Disposition"] = 'attachment; filename="holdings-export.zip"'
        return response


class AdminUserListView(generics.ListAPIView):
    """Admin-only search/list view of registered users."""

    permission_classes = [IsRoleAdmin]
    serializer_class = AdminUserSerializer

    def get_queryset(self):
        # Annotated rather than serialized per row: "does this member actually
        # use the product" is the first question an operator asks, and a
        # SerializerMethodField counting `obj.accounts` is an N+1 query.
        queryset = User.objects.annotate(
            accounts_count=Count("accounts", distinct=True)
        ).order_by("-date_joined")
        search = self.request.query_params.get("search")
        if search:
            queryset = queryset.filter(Q(email__icontains=search) | Q(phone__icontains=search))
        active = self.request.query_params.get("active")
        if active in ("0", "1"):
            queryset = queryset.filter(is_active=active == "1")
        return queryset


class AdminUserDetailView(APIView):
    """Deactivate or reinstate a member. The only ban lever there is.

    `is_active` is checked by `JWTAuthentication.get_user`, so clearing it stops
    the *access* token at once -- but a live refresh token would still mint new
    ones for up to its full lifetime, which is how a ban becomes a ban that did
    not take. `_revoke_all` closes that.

    Two refusals, both 400 with a reason rather than a later 500: an operator
    cannot lock themselves out mid-session, and the last active superuser cannot
    be removed, which would leave the installation with no way back into its own
    admin.
    """

    permission_classes = [IsRoleAdmin]

    def patch(self, request, pk: int):
        if not isinstance(request.data, dict) or "is_active" not in request.data:
            return Response({"is_active": ["This field is required."]}, status=400)
        form = AdminUserSerializer(data=request.data, partial=True)
        form.is_valid(raise_exception=True)
        is_active = form.validated_data["is_active"]

        with transaction.atomic():
            # Lock the complete active-superuser set in a stable order before
            # deciding whether one may be removed. Locking only the target
            # leaves two simultaneous requests free to each see the other root
            # and remove both. This is the invariant's serialization point.
            if not is_active:
                list(
                    User.objects.select_for_update()
                    .filter(role=User.Role.ADMIN, is_active=True)
                    .order_by("pk")
                    .values_list("pk", flat=True)
                )
            user = User.objects.select_for_update().filter(pk=pk).first()
            if user is None:
                return Response({"detail": "No such user."}, status=404)
            if not is_active:
                if user.pk == request.user.pk:
                    return Response(
                        {"detail": "You cannot deactivate your own account."}, status=400
                    )
                if user.role == User.Role.ADMIN and not User.objects.filter(
                    role=User.Role.ADMIN, is_active=True
                ).exclude(pk=user.pk).exists():
                    return Response(
                        {"detail": "This is the last active admin."}, status=400
                    )
            serializer = AdminUserSerializer(user, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            if not is_active:
                _revoke_all(user)
        logger.warning(
            "member %s by uid=%s for uid=%s",
            "reinstated" if is_active else "deactivated",
            request.user.pk,
            user.pk,
        )
        fresh = (
            User.objects.annotate(accounts_count=Count("accounts", distinct=True))
            .get(pk=user.pk)
        )
        return Response(AdminUserSerializer(fresh).data)
