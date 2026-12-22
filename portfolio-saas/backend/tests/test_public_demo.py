"""The public example portfolio: off by default, read-only by server rule, and never a member's data."""
import re

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.urls import get_resolver
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.authentication import SentryUserJWTAuthentication
from accounts.demo import DEMO_EMAIL, READ_ONLY, READS
from accounts.models import User
from portfolio.models import Account, LedgerEntry
from tests.test_seed_showcase import story  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_throttles():
    cache.clear()


@pytest.fixture
def demo_account(settings):
    settings.DEMO_ENABLED = True
    user = User.objects.create_user(DEMO_EMAIL, None, first_name="Demo")
    return Account.objects.create(user=user, name="Family")


def _client(token):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.fixture
def visitor(demo_account):
    response = APIClient().post("/api/auth/demo/")
    assert response.status_code == 200
    return _client(response.json()["access"])


def _routes(patterns=None, prefix=""):
    """Every /api/ route as (path with ids filled in, route name, view class)."""
    for entry in get_resolver().url_patterns if patterns is None else patterns:
        path = prefix + str(entry.pattern)
        if hasattr(entry, "url_patterns"):
            yield from _routes(entry.url_patterns, path)
        elif path.startswith("api/"):
            filled = re.sub(r"<int:\w+>", "1", re.sub(r"<str:\w+>", "x", path))
            yield f"/{filled}", entry.name, getattr(entry.callback, "view_class", None)


def _guarded(view):
    return view is not None and SentryUserJWTAuthentication in view.authentication_classes


def test_it_is_off_by_default():
    from django.conf import settings

    assert settings.DEMO_ENABLED is False
    User.objects.create_user(DEMO_EMAIL, None)
    assert APIClient().post("/api/auth/demo/").status_code == 404
    assert APIClient().get("/api/auth/registration/").json()["demo_open"] is False


def test_opening_it_sets_no_cookie_and_hands_out_no_refresh_token(demo_account):
    response = APIClient().post("/api/auth/demo/")

    assert set(response.json()) == {"access"}
    assert not response.cookies
    assert APIClient().get("/api/auth/registration/").json()["demo_open"] is True


def test_a_visitor_sees_the_example_and_nothing_of_a_member(visitor, demo_account, make_user):
    theirs = Account.objects.create(user=make_user(), name="Private")

    assert [a["id"] for a in visitor.get("/api/accounts/").json()] == [demo_account.id]
    assert visitor.get(f"/api/accounts/{theirs.id}/").status_code == 404
    me = visitor.get("/api/auth/me/").json()
    assert (me["email"], me["is_demo"], me["role"]) == (DEMO_EMAIL, True, "user")


def test_the_server_refuses_every_write_on_every_route(visitor):
    checked = 0
    for path, _name, view in _routes():
        if not _guarded(view):
            continue
        for method in ("post", "put", "patch", "delete"):
            response = getattr(visitor, method)(path, {}, format="json")
            assert response.status_code == 403, f"{method} {path} answered {response.status_code}"
            assert response.json()["detail"] == READ_ONLY
            checked += 1
    assert checked > 200, f"only {checked} write attempts; the route walk no longer finds the API"


def test_reads_outside_the_list_are_refused_and_the_list_names_real_routes(visitor):
    names = {name for _path, name, _view in _routes()}
    assert READS <= names, f"not routes any more: {READS - names}"

    refused = 0
    for path, name, view in _routes():
        if _guarded(view) and name not in READS:
            assert visitor.get(path).status_code == 403, path
            refused += 1
    assert refused
    assert visitor.get("/api/auth/export/").status_code == 403


def test_turning_it_off_ends_sessions_already_open(visitor, settings):
    assert visitor.get("/api/accounts/").status_code == 200
    settings.DEMO_ENABLED = False
    assert visitor.get("/api/accounts/").status_code == 401


def test_an_account_with_a_password_is_never_opened(settings, make_user):
    settings.DEMO_ENABLED = True
    Account.objects.create(user=make_user(email=DEMO_EMAIL), name="Someone's")

    assert APIClient().post("/api/auth/demo/").status_code == 404
    with pytest.raises(CommandError, match="has a password"):
        call_command("seed_showcase", "--public-demo", "--reset")


def test_members_keep_full_use_of_their_own_account(settings, make_user):
    settings.DEMO_ENABLED = True
    user = make_user()
    response = _client(AccessToken.for_user(user)).post("/api/accounts/", {"name": "Mine"}, format="json")
    assert response.status_code == 201


def test_opening_it_is_rate_limited(demo_account):
    codes = [APIClient().post("/api/auth/demo/").status_code for _ in range(21)]
    assert codes == [200] * 20 + [429]


def test_the_seeder_builds_it_without_a_password_or_a_paid_research_run(story, settings):  # noqa: F811
    from research.models import ResearchRun

    settings.DEMO_ENABLED = True
    call_command("seed_showcase", "--public-demo")

    user = User.objects.get(email=DEMO_EMAIL)
    assert not user.has_usable_password()
    assert LedgerEntry.objects.filter(account__user=user).exists()
    assert not ResearchRun.objects.exists()
    assert APIClient().post("/api/auth/demo/").status_code == 200
