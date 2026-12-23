"""Sign-in with a phone code. One test per rule in `accounts/phone.py` and its views."""
import csv
import io
import logging
import zipfile
from datetime import timedelta
from unittest import mock

import pytest
import requests
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import phone, sms
from accounts.models import User
from accounts.tasks import delete_unconfirmed_users
from perf.models import DailyUsage

pytestmark = pytest.mark.django_db

LOCAL, STORED = "09121234567", "+989121234567"
PASSWORD = "Sup3rSecret!"


@pytest.fixture(autouse=True)
def phone_on(settings, tmp_path):
    cache.clear()
    settings.PHONE_SIGN_IN_ENABLED = True
    settings.SMS_SENDER = "pretend"
    settings.SMS_PRETEND_FILE = str(tmp_path / "sms.txt")
    settings.REGISTRATION_OPEN = True
    settings.SIGNUP_MIN_FREE_GB = 0
    yield
    cache.clear()


def messages():
    path = sms.PretendSender.path()
    return [line.split() for line in path.read_text().splitlines()] if path.exists() else []


def last_code():
    return messages()[-1][1]


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def post(path, body, client=None):
    return (client or APIClient()).post(f"/api/auth/{path}", body, format="json")


def ask(number=LOCAL):
    return post("phone/code/", {"phone": number})


def enter(code, number=LOCAL, client=None):
    return post("phone/sign-in/", {"phone": number, "sms_code": code}, client)


def allow_another_code():
    """Skip the one-minute wait without touching the codes or the counters."""
    for key in [k for k in cache._cache if "phone:wait:" in k]:
        cache.delete(key.split(":", 2)[2])


def signed_in(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def sign_up(number=LOCAL):
    assert ask(number).status_code == 200
    assert enter(last_code(), number).status_code == 200
    return User.objects.get(phone=phone.normalize(number))


# --- the switch -------------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"PHONE_SIGN_IN_ENABLED": False},
    {"SMS_SENDER": ""},
    {"SMS_SENDER": "pretend", "ENVIRONMENT": "production"},
    {"SMS_SENDER": "kavenegar", "KAVENEGAR_API_KEY": "", "KAVENEGAR_TEMPLATE": "login"},
    {"SMS_SENDER": "kavenegar", "KAVENEGAR_API_KEY": "k", "KAVENEGAR_TEMPLATE": ""},
])
def test_hidden_unless_switched_on_and_able_to_send(change):
    with override_settings(**change):
        flags = APIClient().get("/api/auth/registration/").json()
        assert flags["phone_sign_in"] is False and flags["phone_sign_up_open"] is False
        assert ask().status_code == 404
        assert enter("123456").status_code == 404
    assert messages() == []


def test_status_route_offers_it_when_ready():
    assert APIClient().get("/api/auth/registration/").json()["phone_sign_in"] is True


# --- one number, one form, one account --------------------------------------


@pytest.mark.parametrize("written", [
    "09121234567", "9121234567", "+989121234567", "00989121234567", "989121234567",
    "+98 (0) 912 123 4567", "0912-123-4567", "۰۹۱۲۱۲۳۴۵۶۷", "٠٩١٢١٢٣٤٥٦٧",
    "\u202a+98 912 123 4567\u202c",
])
def test_every_way_of_writing_a_number_is_one_number(written):
    assert phone.normalize(written) == STORED


@pytest.mark.parametrize("bad", ["", None, 9121234567, "0912123456", "091212345678", "02112345678", "+14155550100", "abc"])
def test_anything_else_is_refused(bad):
    response = ask(bad)
    assert (response.status_code, response.json()["reason"]) == (400, "phone_invalid")
    assert messages() == []


def test_sign_up_then_sign_in_is_the_same_account():
    first = sign_up("0912 123 4567")
    allow_another_code()
    again = sign_up("+98۹۱۲۱۲۳۴۵۶۷")
    assert again.pk == first.pk
    assert User.objects.count() == 1
    assert first.phone == STORED


def test_session_matches_an_email_sign_in():
    ask()
    client = APIClient()
    response = enter(last_code(), client=client)
    assert set(response.json()) == {"access", "session_expires_at"}
    assert response.cookies["ps_refresh"]["httponly"]
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.json()['access']}")
    me = client.get("/api/auth/me/").json()
    assert me["phone"] == STORED
    assert me["email"] == "", "the placeholder address must not be shown"
    assert User.objects.get().last_login is not None


def test_native_app_gets_its_refresh_token_only_on_its_own_origin():
    ask()
    assert post("mobile/phone/sign-in/", {"phone": LOCAL, "sms_code": last_code()}).status_code == 403
    response = post(
        "mobile/phone/sign-in/", {"phone": LOCAL, "sms_code": last_code()},
        APIClient(HTTP_ORIGIN="capacitor://localhost"),
    )
    assert response.status_code == 200
    assert response.json()["refresh"] and response.json()["user"]["phone"] == STORED


# --- the code ---------------------------------------------------------------


def test_code_is_stored_only_as_a_hash():
    ask()
    code = last_code()
    assert len(code) == phone.CODE_DIGITS
    kept = [str(cache.get(k.split(":", 2)[2])) + k for k in list(cache._cache) if "phone:" in k]
    assert kept
    assert not any(code in item or "9121234567" in item for item in kept)


def test_code_accepts_persian_digits():
    ask()
    persian = last_code().translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    assert enter(persian).status_code == 200


def test_code_works_once():
    ask()
    code = last_code()
    assert enter(code).status_code == 200
    assert enter(code).json()["reason"] == "code_expired"


def test_code_is_short_lived(monkeypatch):
    monkeypatch.setattr(phone, "CODE_SECONDS", 0)
    ask()
    response = enter(last_code())
    assert (response.status_code, response.json()["reason"]) == (400, "code_expired")
    assert not User.objects.exists()


def test_wrong_code_then_right_code():
    ask()
    code = last_code()
    assert enter(wrong(code)).json()["reason"] == "code_wrong"
    assert enter(code).status_code == 200


def test_tries_are_limited_and_the_right_code_then_fails():
    ask()
    code = last_code()
    reasons = [enter(wrong(code)).json()["reason"] for _ in range(phone.MAX_TRIES)]
    assert reasons == ["code_wrong"] * (phone.MAX_TRIES - 1) + ["code_too_many_tries"]
    assert enter(code).json()["reason"] == "code_expired"
    assert not User.objects.exists()


def test_a_new_code_replaces_the_old_one():
    ask()
    old = last_code()
    allow_another_code()
    with mock.patch("accounts.phone.secrets.randbelow", return_value=int(wrong(old))):
        ask()
    assert enter(old).json()["reason"] == "code_wrong"
    assert enter(last_code()).status_code == 200


def test_code_for_one_number_does_not_open_another():
    ask()
    code = last_code()
    assert enter(code, "09350000000").json()["reason"] == "code_expired"


# --- limits -----------------------------------------------------------------


def test_one_code_a_minute_per_number():
    assert ask().json()["resend_in"] == phone.RESEND_SECONDS
    response = ask("+989121234567")
    assert (response.status_code, response.json()["reason"]) == (429, "phone_wait")
    assert 0 < response.json()["retry_after"] <= phone.RESEND_SECONDS
    assert len(messages()) == 1
    assert ask("09350000000").status_code == 200, "another number is not affected"


@pytest.mark.parametrize("name", ["PHONE_CODES_PER_HOUR", "PHONE_CODES_PER_DAY"])
def test_codes_per_number_are_capped(settings, name):
    setattr(settings, name, 2)
    for _ in range(2):
        assert ask().status_code == 200
        allow_another_code()
    response = ask()
    assert (response.status_code, response.json()["reason"]) == (429, "phone_too_many_codes")
    assert len(messages()) == 2


def test_the_whole_site_has_a_daily_ceiling(settings):
    settings.PHONE_CODES_SITE_PER_DAY = 1
    assert ask().status_code == 200
    response = ask("09350000000")
    assert (response.status_code, response.json()["reason"]) == (503, "sms_busy")


@pytest.mark.parametrize("scope,call", [("phone_code", ask), ("phone_check", lambda: enter("000000"))])
def test_limit_per_address(scope, call):
    from accounts.phone_views import PhoneCodeView, PhoneSignInView

    view = PhoneCodeView if scope == "phone_code" else PhoneSignInView
    assert view.throttle_scope == scope
    with mock.patch(
        "rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES", {scope: "2/hour"}
    ):
        answers = [call().status_code for _ in range(3)]
    assert answers[2] == 429
    # The third answer is the address limit, not a per-number one.
    with mock.patch(
        "rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES", {scope: "2/hour"}
    ):
        assert "reason" not in call().json()


# --- says nothing about who is a member -------------------------------------


def test_same_answer_for_known_unknown_and_banned_numbers():
    User.objects.create_phone_user(STORED)
    banned = User.objects.create_phone_user("+989350000001")
    User.objects.filter(pk=banned.pk).update(is_active=False)
    answers = [ask(n) for n in (LOCAL, "09350000001", "09350000002")]
    assert {(a.status_code, a.content) for a in answers} == {(200, answers[0].content)}
    assert len(messages()) == 3, "a silent refusal would itself be an answer"
    wrongs = [enter(wrong(code), number).content for number, code in messages()]
    assert len(set(wrongs)) == 1


def test_banned_member_is_refused_after_the_code():
    user = User.objects.create_phone_user(STORED)
    User.objects.filter(pk=user.pk).update(is_active=False)
    ask()
    response = enter(last_code())
    assert (response.status_code, response.json()["reason"]) == (403, "account_closed")


def test_closed_sign_up_still_lets_members_in(settings):
    settings.REGISTRATION_OPEN = False
    ask()
    assert enter(last_code()).json()["reason"] == "signup_closed"
    assert not User.objects.exists()
    User.objects.create_phone_user(STORED)
    allow_another_code()
    ask()
    assert enter(last_code()).status_code == 200


def test_phone_sign_up_counts_toward_the_daily_cap(settings):
    settings.REGISTRATION_DAILY_CAP = 1
    sign_up()
    ask("09350000000")
    assert enter(last_code(), "09350000000").json()["reason"] == "signup_daily_cap"


# Three ways a live server can stand. Only the disk and a working channel decide.
NO_MAIL = {
    "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
    "EMAIL_HOST": "localhost",
    "ENVIRONMENT": "production",
}
REAL_SMS = {"SMS_SENDER": "kavenegar", "KAVENEGAR_API_KEY": "k", "KAVENEGAR_TEMPLATE": "login"}


def status_flags():
    return APIClient().get("/api/auth/registration/").json()


def test_real_sms_opens_sign_up_while_mail_is_not_set_up():
    with override_settings(**NO_MAIL, **REAL_SMS), mock.patch.object(sms.KavenegarSender, "send_code") as send:
        flags = status_flags()
        assert (flags["registration_open"], flags["phone_sign_up_open"], flags["email_sign_up_open"]) == (True, True, False)
        assert ask().status_code == 200
        assert enter(send.call_args.args[1]).status_code == 200
    assert User.objects.get().phone == STORED


def test_a_full_disk_closes_phone_sign_up_too():
    with override_settings(SIGNUP_MIN_FREE_GB=10**9, **REAL_SMS):
        flags = status_flags()
        assert flags["phone_sign_in"] is True and flags["phone_sign_up_open"] is False
    with override_settings(SIGNUP_MIN_FREE_GB=10**9):
        ask()
        assert enter(last_code()).json()["reason"] == "signup_closed"
    assert not User.objects.exists()


def test_the_pretend_sender_never_opens_a_live_site():
    with override_settings(**NO_MAIL):
        flags = status_flags()
        assert not (flags["phone_sign_in"] or flags["phone_sign_up_open"] or flags["registration_open"])
        assert ask().status_code == 404
    assert messages() == []


def test_a_phone_sign_up_is_counted_once_and_a_sign_in_is_not():
    sign_up()
    allow_another_code()
    ask()
    assert enter(last_code()).status_code == 200
    assert DailyUsage.objects.get(event="signup").count == 1


# --- never in a log, never to a stranger's screen ---------------------------


def test_no_code_or_number_in_any_log(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    ask()
    code = last_code()
    enter(wrong(code))
    enter(code)
    everything = caplog.text + "".join(capsys.readouterr())
    assert code not in everything
    assert "9121234567" not in everything


KAVENEGAR = {"SMS_SENDER": "kavenegar", "KAVENEGAR_API_KEY": "KEY-IN-URL", "KAVENEGAR_TEMPLATE": "login"}


def reply(http, status):
    response = mock.Mock(status_code=http)
    response.json.return_value = {"return": {"status": status, "message": "x"}, "entries": None}
    return response


def test_kavenegar_request_matches_its_documentation():
    with override_settings(**KAVENEGAR), mock.patch("accounts.sms.requests.post", return_value=reply(200, 200)) as call:
        assert ask().status_code == 200
    (url,), sent = call.call_args
    assert url == "https://api.kavenegar.com/v1/KEY-IN-URL/verify/lookup.json"
    assert sent["data"]["receptor"] == LOCAL
    assert sent["data"]["template"] == "login"
    assert len(sent["data"]["token"]) == phone.CODE_DIGITS
    assert sent["timeout"]


@pytest.mark.parametrize("outcome", [
    {"return_value": reply(418, 418)},
    {"return_value": reply(200, 424)},
    {"return_value": mock.Mock(status_code=502, json=mock.Mock(side_effect=ValueError))},
    {"side_effect": requests.ConnectionError("https://api.kavenegar.com/v1/KEY-IN-URL/verify")},
])
def test_a_failed_send_is_said_plainly_and_leaks_nothing(outcome, caplog):
    with override_settings(**KAVENEGAR), mock.patch("accounts.sms.requests.post", **outcome):
        response = ask()
        assert (response.status_code, response.json()["reason"]) == (503, "sms_failed")
        assert ask().json()["reason"] == "sms_failed", "our failure must not start the wait"
    assert "KEY-IN-URL" not in caplog.text + response.content.decode()
    assert "9121234567" not in caplog.text


def test_error_reports_drop_the_code_the_number_and_the_provider_url():
    from config.observability import PHONE_SIGN_IN_FIELDS, drop_sms_breadcrumb

    assert {"sms_code", "phone", "number"} <= set(PHONE_SIGN_IN_FIELDS)
    assert drop_sms_breadcrumb({"data": {"url": "https://api.kavenegar.com/v1/KEY"}}, {}) is None
    other = {"data": {"url": "https://example.com"}}
    assert drop_sms_breadcrumb(other, {}) is other


# --- an email member and their number ---------------------------------------


@pytest.fixture
def member():
    return User.objects.create_user(email="member@test.test", password=PASSWORD)


def link(member, number=LOCAL):
    client = signed_in(member)
    sent = post("phone/link/code/", {"phone": number, "password": PASSWORD}, client)
    assert sent.status_code == 200, sent.json()
    return post("phone/link/", {"phone": number, "sms_code": last_code()}, client)


def test_email_member_adds_a_phone_and_signs_in_both_ways(member):
    response = link(member)
    assert response.json()["phone"] == STORED and response.json()["email"] == "member@test.test"
    ask()
    assert enter(last_code()).status_code == 200
    assert post("login/", {"email": "member@test.test", "password": PASSWORD}).status_code == 200
    assert User.objects.count() == 1


def test_adding_a_phone_needs_the_password_and_a_session(member):
    assert post("phone/link/code/", {"phone": LOCAL, "password": PASSWORD}).status_code == 401
    response = post("phone/link/code/", {"phone": LOCAL, "password": "nope"}, signed_in(member))
    assert response.json()["reason"] == "password_wrong"
    assert messages() == []


def test_a_sign_in_code_cannot_add_a_phone(member):
    ask()
    response = post("phone/link/", {"phone": LOCAL, "sms_code": last_code()}, signed_in(member))
    assert response.json()["reason"] == "code_expired"
    member.refresh_from_db()
    assert member.phone is None


def test_a_number_on_another_account_is_refused_only_after_the_code(member):
    User.objects.create_phone_user(STORED)
    response = link(member)
    assert (response.status_code, response.json()["reason"]) == (409, "phone_taken")
    member.refresh_from_db()
    assert member.phone is None


def test_losing_the_phone_does_not_lock_an_email_member_out(member):
    link(member)
    client = signed_in(User.objects.get(pk=member.pk))
    refused = client.delete("/api/auth/phone/link/", {"password": "nope"}, format="json")
    assert refused.json()["reason"] == "password_wrong"
    removed = client.delete("/api/auth/phone/link/", {"password": PASSWORD}, format="json")
    assert removed.status_code == 200 and removed.json()["phone"] is None
    assert post("login/", {"email": "member@test.test", "password": PASSWORD}).status_code == 200
    # Whoever gets the old number now opens a new account, not this one.
    ask()
    enter(last_code())
    assert User.objects.get(phone=STORED).pk != member.pk


# --- a phone-only member: deletion, export, reset, sign-out everywhere ------


def test_phone_only_member_deletes_with_a_code():
    user = sign_up()
    client = signed_in(user)
    no_code = client.delete("/api/auth/me/", {"confirmation": "DELETE"}, format="json")
    assert no_code.status_code == 400
    allow_another_code()
    ask()  # a sign-in code is not a deletion code
    body = {"confirmation": "DELETE", "sms_code": last_code()}
    assert client.delete("/api/auth/me/", body, format="json").status_code == 400
    assert post("phone/delete-code/", {}, client).status_code == 200
    body["sms_code"] = last_code()
    assert client.delete("/api/auth/me/", body, format="json").status_code == 204
    assert not User.objects.exists()


def test_email_member_still_deletes_with_a_password(member):
    link(member)
    client = signed_in(User.objects.get(pk=member.pk))
    assert post("phone/delete-code/", {}, client).json()["reason"] == "password_needed"
    body = {"confirmation": "DELETE", "password": PASSWORD}
    assert client.delete("/api/auth/me/", body, format="json").status_code == 204


def test_export_has_the_number_and_no_placeholder():
    response = signed_in(sign_up()).get("/api/auth/export/")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        (row,) = csv.DictReader(io.StringIO(archive.read("profile.csv").decode()))
    assert (row["phone"], row["email"]) == (STORED, "")


def test_phone_only_member_has_no_password_to_reset(mailoutbox):
    user = sign_up()
    assert not user.has_usable_password() and not user.has_email
    assert post("password-reset/", {"email": user.email}).status_code == 200
    assert mailoutbox == []
    admin = User.objects.create_superuser(email="root@test.test", password=PASSWORD)
    assert post("admin/password-reset-link/", {"email": user.email}, signed_in(admin)).status_code == 404


def test_phone_only_member_cannot_strip_their_only_way_in():
    client = signed_in(sign_up())
    assert client.delete("/api/auth/phone/link/", {}, format="json").json()["reason"] == "phone_only"
    assert post("phone/link/code/", {"phone": "09350000000"}, client).json()["reason"] == "phone_only"


def test_sign_out_everywhere_ends_phone_sessions():
    ask()
    client = APIClient()
    access = enter(last_code(), client=client).json()["access"]
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    refresh = client.cookies["ps_refresh"].value
    assert client.post("/api/auth/logout-all/").status_code == 204
    client.cookies["ps_refresh"] = refresh
    assert client.post("/api/token/refresh/").status_code == 401


def test_phone_members_are_not_swept_as_unconfirmed():
    user = sign_up()
    User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=60))
    delete_unconfirmed_users()
    assert User.objects.filter(pk=user.pk).exists()
