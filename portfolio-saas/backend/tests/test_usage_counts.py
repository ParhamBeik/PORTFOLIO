"""Daily usage totals: what is counted, on which day, and that nothing else is kept."""
from datetime import timedelta
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command
from rest_framework.test import APIClient

from marketdata.jalali import tehran_day
from perf import usage
from perf.models import DailyUsage

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_throttles():
    cache.clear()


def _send(body):
    return APIClient().post("/api/perf/usage/", body, format="json").status_code


def _rows():
    return {(row.day, row.event): row.count for row in DailyUsage.objects.all()}


def test_events_add_up_to_one_row_a_day():
    assert [_send({"event": "visit"}) for _ in range(3)] == [204, 204, 204]
    assert _send({"event": "demo"}) == 204
    assert _rows() == {(tehran_day(), "visit"): 3, (tehran_day(), "demo"): 1}


def test_a_return_belongs_to_the_day_the_browser_first_came():
    assert _send({"event": "returned", "days": 9}) == 204
    assert _rows() == {(tehran_day() - timedelta(days=9), "returned"): 1}


@pytest.mark.parametrize("body", [
    {}, [], {"event": "signup"}, {"event": "anything"}, {"event": ["visit"]},
    {"event": "returned"}, {"event": "returned", "days": 6}, {"event": "returned", "days": 14},
    {"event": "returned", "days": "9"}, {"event": "returned", "days": True},
])
def test_anything_else_is_refused_and_leaves_no_row(body):
    assert _send(body) == 400
    assert not DailyUsage.objects.exists()


def test_the_table_has_no_room_for_who_or_when():
    assert {field.name for field in DailyUsage._meta.get_fields()} == {"id", "day", "event", "count"}


def test_weekly_totals_and_the_printed_report():
    today = tehran_day()
    for days_ago, event, count in [(0, "visit", 4), (6, "visit", 6), (7, "visit", 5), (30, "visit", 8), (30, "returned", 2)]:
        DailyUsage.objects.create(day=today - timedelta(days=days_ago), event=event, count=count)

    rows = usage.weekly(5)
    assert [row["visit"] for row in rows] == [10, 5, 0, 0, 8]
    assert [row["complete"] for row in rows] == [False, False, True, True, True]

    out = StringIO()
    call_command("usage_report", "--weeks", "5", stdout=out)
    assert "2 (25%)" in out.getvalue()
    assert "so far" in out.getvalue()


@pytest.mark.parametrize("way", ["link", "password reset"])
def test_a_new_member_counts_once_when_the_address_is_confirmed(way):
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    from accounts.models import User
    from accounts.views import CONFIRM_TOKEN, RESET_TOKEN

    user = User.objects.create_user("new@test.test", "Sup3rSecret!", email_confirmed_at=None)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    if way == "link":
        path, body = "/api/auth/verify-email/", {"uid": uid, "token": CONFIRM_TOKEN.make_token(user)}
    else:
        path, body = "/api/auth/password-reset/confirm/", {
            "uid": uid, "token": RESET_TOKEN.make_token(user),
            "new_password": "An0therSecret!", "confirm_password": "An0therSecret!"}
    assert APIClient().post(path, body, format="json").status_code == 200
    APIClient().post(path, body, format="json")
    assert _rows() == {(tehran_day(), "signup"): 1}
