"""Price and filing alerts: when one fires, when it stays quiet, and for whom.

The checks are driven the way beat drives them, through stored `Price` and
`CodalAnnouncement` rows, so the unit a row is stored in is part of every test.
"""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from marketdata import jalali
from marketdata.currency import convert_quote
from marketdata.models import CodalAnnouncement, MarketInstrument
from portfolio.models import Account, Alert, AlertEvent, Asset, Holding, Price, WatchlistItem
from portfolio.services import alert_delivery, alerts
from portfolio.tasks import check_alerts, prune_alert_messages

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 12, 20, 12, 0, tzinfo=jalali.TEHRAN)


@pytest.fixture
def user(make_user, asset_catalog):
    return make_user(email="alerts@test.test")


@pytest.fixture
def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def clock(monkeypatch):
    """Freeze Django's clock at noon in Tehran; call it to move the clock."""
    now = {"at": NOON}
    monkeypatch.setattr(timezone, "now", lambda: now["at"])

    def move(**delta):
        now["at"] += timedelta(**delta)
        return now["at"]

    return move


def post(client, **body):
    response = client.post("/api/alerts/", body, format="json")
    assert response.status_code == 201, response.content
    return response.json()


def fired():
    return AlertEvent.objects.count()


def play(write_prices, key, *prices):
    """Store each price, run the minute's check, and say how many fired at each."""
    out = []
    for price in prices:
        write_prices({key: Decimal(price)})
        before = fired()
        check_alerts()
        out.append(fired() - before)
    return out


# ------------------------------------------------------------- crossing a price


def test_above_fires_once_per_crossing_and_ignores_a_wobble(client, write_prices):
    write_prices({"emami_coin": Decimal("179000000")})
    post(client, kind="price_above", asset_key="emami_coin", threshold="180000000", threshold_unit="toman")

    assert play(
        write_prices, "emami_coin",
        "179900000",  # below
        "180000000",  # reaches it: tell
        "181000000",  # still above
        "179500000",  # a dip of 0.28% is a wobble
        "180500000",  # so this is not a new crossing
        "179000000",  # back by 0.56%
        "180200000",  # a second real crossing: tell
    ) == [0, 1, 0, 0, 0, 0, 1]


def test_below_fires_once_per_crossing(client, write_prices):
    write_prices({"emami_coin": Decimal("181000000")})
    post(client, kind="price_below", asset_key="emami_coin", threshold="180000000", threshold_unit="toman")

    assert play(
        write_prices, "emami_coin",
        "180100000", "179999999", "170000000", "180500000", "179000000", "181000000", "180000000",
    ) == [0, 1, 0, 0, 0, 0, 1]


def test_the_same_price_checked_again_and_again_says_nothing_new(client, write_prices):
    write_prices({"emami_coin": Decimal("100")})
    post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    write_prices({"emami_coin": Decimal("160")})
    for _ in range(5):
        check_alerts()
    assert fired() == 1


def test_a_check_working_from_an_old_read_cannot_fire_a_second_time(client, write_prices):
    """Celery may deliver one tick twice; both copies read the alert as armed."""
    write_prices({"emami_coin": Decimal("100")})
    alert_id = post(client, kind="price_above", asset_key="emami_coin", threshold="150",
                    threshold_unit="toman")["id"]
    stale = Alert.objects.select_related("asset").get(pk=alert_id)
    write_prices({"emami_coin": Decimal("160")})
    check_alerts()
    again = alerts._fire(
        alerts._unchanged(stale).filter(armed=stale.armed), stale, {"armed": False}, price=160
    )
    assert again == [] and fired() == 1


def test_a_price_already_past_the_value_waits_for_the_next_crossing(client, write_prices):
    write_prices({"emami_coin": Decimal("200")})
    created = post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    assert created["already_past"] is True
    assert play(write_prices, "emami_coin", "210", "140", "155") == [0, 0, 1]


def test_an_asset_with_no_price_yet_takes_its_first_price_as_the_start(client, write_prices):
    post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    assert play(write_prices, "emami_coin", "200", "140", "155") == [0, 0, 1]


# ------------------------------------------------------------------------ units


def test_convert_quote_is_exact_and_refuses_an_unknown_unit():
    assert convert_quote(Decimal("361.5"), from_unit="toman", to_unit="rial") == Decimal("3615")
    assert convert_quote(Decimal("3615"), from_unit="rial", to_unit="toman") == Decimal("361.5")
    assert convert_quote(Decimal("7"), from_unit="rial", to_unit="rial") == 7
    for bad in ("", "IRR", "usd"):
        with pytest.raises(ValueError):
            convert_quote(1, from_unit=bad, to_unit="rial")


def test_a_share_is_compared_in_rial_whichever_unit_was_typed(client, write_prices):
    """The exchange quotes Rial. 400 Toman and 4,000 Rial are the same price."""
    write_prices({"kama_stock": Decimal("3610")})
    post(client, kind="price_above", asset_key="kama_stock", threshold="400", threshold_unit="toman")
    post(client, kind="price_above", asset_key="kama_stock", threshold="4000", threshold_unit="rial")

    # 3,990 Rial is far above "400" as a bare number and must not fire.
    assert play(write_prices, "kama_stock", "3990", "4000") == [0, 2]
    rows = client.get("/api/alerts/messages/").json()["results"]
    assert {(r["threshold_unit"], Decimal(r["price"]), r["asset"]["quote_unit"]) for r in rows} == {
        ("toman", Decimal("4000"), "rial"), ("rial", Decimal("4000"), "rial"),
    }


def test_gold_is_quoted_in_toman_so_a_rial_value_is_divided(client, write_prices):
    write_prices({"emami_coin": Decimal("179000000")})
    post(client, kind="price_above", asset_key="emami_coin", threshold="1800000000", threshold_unit="rial")
    assert play(write_prices, "emami_coin", "179999999", "180000000") == [0, 1]


# ------------------------------------------------------------------ daily moves


def _price_at(asset, value, at, **kwargs):
    defaults = {"source": "API", "price_unit": Price.Unit.IRR if asset.tse_symbol else Price.Unit.IRT,
                "price_unit_verified": True, **kwargs}
    row = Price.objects.create(asset=asset, price=Decimal(value), **defaults)
    Price.objects.filter(pk=row.pk).update(fetched_at=at)


def test_daily_move_is_measured_from_yesterdays_last_price(client, asset_catalog, clock):
    share = asset_catalog["kama_stock"]
    _price_at(share, "900", NOON - timedelta(days=1, hours=3))
    _price_at(share, "1000", NOON - timedelta(days=1))
    post(client, kind="daily_move", asset_key="kama_stock", percent="5")

    def tick(price):
        _price_at(share, price, clock(minutes=1))
        before = fired()
        alerts.check_daily_moves()
        return fired() - before

    # +4.9%, +5%, more of the same, a fall of 5%, and the rise again.
    assert [tick(p) for p in ("1049", "1050", "1090", "950", "1060")] == [0, 1, 0, 1, 0]
    assert list(AlertEvent.objects.order_by("id").values_list("change_pct", flat=True)) == [
        Decimal("5.00"), Decimal("-5.00"),
    ]
    # Tomorrow starts from today's last price, 1,060.
    clock(days=1)
    assert [tick(p) for p in ("1100", "1113")] == [0, 1]


def test_a_close_filed_after_midnight_is_the_baseline_and_not_a_move(client, asset_catalog, clock):
    share = asset_catalog["kama_stock"]
    _price_at(share, "1000", NOON - timedelta(days=1))
    post(client, kind="daily_move", asset_key="kama_stock", percent="5")
    _price_at(share, "940", NOON - timedelta(hours=11, minutes=20), source="ARCHIVE")
    assert alerts.check_daily_moves() == 0
    # Today's own close, filed in the afternoon, is no baseline for today.
    _price_at(share, "990", clock(hours=4), source="ARCHIVE")
    _price_at(share, "987", clock(minutes=1))  # +5% on 940, -1.3% on 1,000
    assert alerts.check_daily_moves() == 1


def test_a_price_from_before_an_outage_is_not_yesterdays(client, asset_catalog, clock, monkeypatch):
    share = asset_catalog["kama_stock"]
    _price_at(share, "1000", NOON - timedelta(days=9))
    post(client, kind="daily_move", asset_key="kama_stock", percent="5")
    _price_at(share, "1120", clock(minutes=1))
    sessions = {"n": 6}
    monkeypatch.setattr(alerts.calendars, "sessions_between", lambda *a, **k: sessions["n"])
    assert alerts.check_daily_moves() == 0
    sessions["n"] = 1  # nine days of holiday: that price is still the last session's
    assert alerts.check_daily_moves() == 1


def test_a_move_that_already_happened_today_is_not_news(client, asset_catalog, clock):
    share = asset_catalog["kama_stock"]
    _price_at(share, "1000", NOON - timedelta(days=1))
    _price_at(share, "1100", NOON - timedelta(hours=1))
    post(client, kind="daily_move", asset_key="kama_stock", percent="5")
    assert alerts.check_daily_moves() == 0
    _price_at(share, "940", clock(minutes=1))
    assert alerts.check_daily_moves() == 1  # the other direction is


def test_a_broken_old_price_is_not_a_move_and_stops_no_other_alert(client, asset_catalog, clock):
    _price_at(asset_catalog["emami_coin"], "1", NOON - timedelta(days=1))
    _price_at(asset_catalog["kama_stock"], "1000", NOON - timedelta(days=1))
    for key in ("emami_coin", "kama_stock"):
        post(client, kind="daily_move", asset_key=key, percent="5")
    _price_at(asset_catalog["emami_coin"], "180000000", clock(minutes=1))
    _price_at(asset_catalog["kama_stock"], "1060", clock(minutes=1))
    assert alerts.check_daily_moves() == 1


# ---------------------------------------------------------------------- filings


def _filing(symbol, at, code="ن-30", **kwargs):
    local = at.astimezone(jalali.TEHRAN)
    return CodalAnnouncement.objects.create(
        symbol=symbol, code=code, title=f"گزارش {symbol} {code}",
        date_publish=jalali.from_gregorian(at),
        time_publish=kwargs.pop("time_publish", local.strftime("%H:%M:%S")),
        link="https://codal.ir/Reports/Decision.aspx?LetterSerial=x", **kwargs,
    )


def _watch(user, symbol, at=NOON - timedelta(days=30)):
    item = WatchlistItem.objects.create(user=user, symbol=symbol)
    WatchlistItem.objects.filter(pk=item.pk).update(created_at=at)


def _hold(user, asset):
    account, _ = Account.objects.get_or_create(user=user, name="Main")
    holding = Holding.objects.create(account=account, asset=asset, quantity=Decimal("10"))
    Holding.objects.filter(pk=holding.pk).update(created_at=NOON - timedelta(days=30))
    return holding


def test_a_new_filing_is_told_once(client, user, clock):
    _watch(user, "فولاد")
    _filing("فولاد", NOON - timedelta(hours=1), code="old")
    post(client, kind="filing", symbol="فولاد")
    check_alerts()
    assert fired() == 0  # published before the alert was set

    clock(minutes=10)
    _filing("فولاد", NOON + timedelta(minutes=5))
    _filing("شپنا", NOON + timedelta(minutes=5))
    for _ in range(3):
        check_alerts()
    row, = client.get("/api/alerts/messages/").json()["results"]
    assert row["filing"]["symbol"] == "فولاد" and row["filing"]["link"].startswith("https://codal.ir/")


def test_all_companies_covers_held_and_watched_and_follows_the_list(client, user, asset_catalog, clock):
    _watch(user, "فولاد")
    holding = _hold(user, asset_catalog["kama_stock"])
    post(client, kind="filing", symbol="")
    clock(minutes=10)
    for symbol in ("فولاد", "کاما", "شپنا"):
        _filing(symbol, NOON + timedelta(minutes=5))
    assert alerts.check_filings() == 2

    # Following شپنا now does not make the filing from five minutes ago news.
    _watch(user, "شپنا", at=clock(minutes=1))
    assert alerts.check_filings() == 0
    holding.delete()
    clock(minutes=10)
    for symbol in ("کاما", "شپنا"):
        _filing(symbol, NOON + timedelta(minutes=15), code="second")
    assert alerts.check_filings() == 1


def test_one_filing_matched_by_two_alerts_is_one_message(client, user, clock):
    _watch(user, "فولاد")
    post(client, kind="filing", symbol="")
    post(client, kind="filing", symbol="فولاد")
    clock(minutes=10)
    _filing("فولاد", NOON + timedelta(minutes=5))
    assert alerts.check_filings() == 1


@pytest.mark.parametrize("deleted, kept", [("فولاد", ""), ("", "فولاد")])
def test_deleting_one_alert_does_not_repeat_its_filing_through_another(client, user, clock, deleted, kept):
    _watch(user, "فولاد")
    _watch(user, "شپنا")
    gone = post(client, kind="filing", symbol=deleted)
    post(client, kind="filing", symbol=kept)
    clock(minutes=10)
    _filing("فولاد", NOON + timedelta(minutes=5))
    if not deleted:
        _filing("شپنا", NOON + timedelta(minutes=5))
    alerts.check_filings()
    assert client.delete(f"/api/alerts/{gone['id']}/").status_code == 204
    assert alerts.check_filings() == 0
    # Only what the remaining alert covers is left.
    rows = client.get("/api/alerts/messages/").json()["results"]
    assert [row["filing"]["symbol"] for row in rows] == ["فولاد"]


def test_a_filing_found_days_late_is_told_and_filled_in_history_is_not(client, user, clock):
    _watch(user, "فولاد")
    post(client, kind="filing", symbol="فولاد")
    clock(days=10)
    _filing("فولاد", NOON + timedelta(days=8), code="late")
    _filing("فولاد", NOON + timedelta(days=1), code="history")
    assert alerts.check_filings() == 1


def test_a_filing_with_no_time_of_day_still_counts_on_its_own_day(client, user, clock):
    _watch(user, "فولاد")
    post(client, kind="filing", symbol="فولاد")
    clock(minutes=10)
    _filing("فولاد", NOON, time_publish="")
    assert alerts.check_filings() == 1


# ------------------------------------------------------------- one person's rows


def test_another_persons_alerts_and_messages_are_hidden(client, user, make_user, write_prices):
    write_prices({"emami_coin": Decimal("100")})
    alert = post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    play(write_prices, "emami_coin", "160")
    event = AlertEvent.objects.get()

    peer = APIClient()
    peer.force_authenticate(make_user(email="peer@test.test"))
    assert peer.get("/api/alerts/").json()["results"] == []
    assert peer.get("/api/alerts/messages/").json()["results"] == []
    assert peer.get("/api/alerts/unread/").json() == {"unread": 0}
    assert peer.patch(f"/api/alerts/{alert['id']}/", {"is_active": False}, format="json").status_code == 404
    assert peer.delete(f"/api/alerts/{alert['id']}/").status_code == 404
    for body in ({"ids": [event.id]}, {"up_to": event.id}):
        peer.post("/api/alerts/messages/read/", body, format="json")

    assert Alert.objects.get().is_active
    assert client.get("/api/alerts/unread/").json() == {"unread": 1}


def test_an_unheld_unwatched_company_is_refused(client, make_user):
    _watch(make_user(email="peer2@test.test"), "فولاد")
    response = client.post("/api/alerts/", {"kind": "filing", "symbol": "فولاد"}, format="json")
    assert response.status_code == 400


def test_a_property_or_a_hand_priced_bar_cannot_carry_a_price_alert(client):
    for key in ("house_asset", "swiss_gold_bar_1g", "no_such_asset", ""):
        response = client.post("/api/alerts/", {
            "kind": "price_above", "asset_key": key, "threshold": "5", "threshold_unit": "toman",
        }, format="json")
        assert response.status_code == 400, key


# -------------------------------------------------------------- list, read, pause


def test_reading_messages_one_by_one_and_up_to_what_was_on_screen(client, user):
    alert = Alert.objects.create(user=user, kind="filing", symbol="")
    first, second, third = (AlertEvent.objects.create(user=user, alert=alert, filing_id=n) for n in range(3))
    read = lambda body: client.post("/api/alerts/messages/read/", body, format="json")  # noqa: E731

    assert read({"ids": [third.id]}).json() == {"unread": 2}
    # `second` arrived after the reader's page was drawn: it stays unread.
    assert read({"up_to": first.id}).json() == {"unread": 1}
    assert [r["read"] for r in client.get("/api/alerts/messages/").json()["results"]] == [True, False, True]
    for bad in ({}, {"ids": "1"}, {"ids": ["x"]}, {"up_to": True}):
        assert read(bad).status_code == 400


def test_messages_come_in_pages_without_gaps(client, user):
    alert = Alert.objects.create(user=user, kind="filing", symbol="")
    ids = [AlertEvent.objects.create(user=user, alert=alert).id for _ in range(35)]
    first = client.get("/api/alerts/messages/").json()
    second = client.get("/api/alerts/messages/", {"before": first["results"][-1]["id"]}).json()
    assert first["more"] is True and second["more"] is False
    assert [r["id"] for r in first["results"] + second["results"]] == ids[::-1]
    assert client.get("/api/alerts/messages/?before=x").status_code == 400


def test_a_paused_alert_is_silent_and_resuming_starts_fresh(client, write_prices):
    write_prices({"emami_coin": Decimal("100")})
    alert = post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    url = f"/api/alerts/{alert['id']}/"
    assert client.patch(url, {"is_active": False}, format="json").json()["is_active"] is False
    assert play(write_prices, "emami_coin", "160") == [0]
    # It crossed while paused, so on resuming that crossing is old news.
    assert client.patch(url, {"is_active": True}, format="json").json()["already_past"] is True
    assert play(write_prices, "emami_coin", "161", "140", "151") == [0, 0, 1]
    assert client.patch(url, {"is_active": "yes"}, format="json").status_code == 400
    assert client.delete(url).status_code == 204
    assert fired() == 0


@pytest.mark.parametrize("body", [
    {"threshold": "0"}, {"threshold": "-5"}, {"threshold": "abc"}, {"threshold": "NaN"},
    {"threshold": "Infinity"}, {"threshold": "1e15"}, {"threshold": "1.23456"}, {"threshold": None},
    {"threshold_unit": ""}, {"threshold_unit": "usd"}, {"kind": "other"},
    {"kind": "daily_move", "percent": "0.4"}, {"kind": "daily_move", "percent": "51"}, {"kind": "daily_move"},
])
def test_a_bad_value_is_a_400(client, body):
    payload = {"kind": "price_above", "asset_key": "emami_coin", "threshold": "5", "threshold_unit": "toman"}
    assert client.post("/api/alerts/", {**payload, **body}, format="json").status_code == 400
    assert not Alert.objects.exists()


def test_a_value_may_be_typed_with_persian_digits_and_separators(client):
    created = post(client, kind="price_above", asset_key="emami_coin",
                   threshold="۱۸۰٬۰۰۰٬۰۰۰٫۵", threshold_unit="toman")
    assert Decimal(created["threshold"]) == Decimal("180000000.5")


def test_the_same_alert_twice_and_one_too_many_are_refused(client, user, settings):
    body = {"kind": "price_above", "asset_key": "emami_coin", "threshold": "5", "threshold_unit": "toman"}
    post(client, **body)
    assert client.post("/api/alerts/", body, format="json").status_code == 400
    post(client, kind="filing", symbol="")
    assert client.post("/api/alerts/", {"kind": "filing"}, format="json").status_code == 400
    with pytest.raises(IntegrityError), transaction.atomic():
        Alert.objects.create(user=user, kind="filing", symbol="")
    settings.MAX_ALERTS_PER_USER = 2
    response = client.post("/api/alerts/", {**body, "threshold": "6"}, format="json")
    assert response.status_code == 400 and "limit" in response.content.decode()


def test_options_offer_live_assets_and_followed_companies(client, user):
    MarketInstrument.objects.create(source="tsetmc", symbol="فولاد", name="فولاد مبارکه",
                                    category=MarketInstrument.Category.STOCK, eligible=True)
    MarketInstrument.objects.create(source="tsetmc", symbol="شپنا", name="پالایش",
                                    category=MarketInstrument.Category.STOCK, eligible=True)
    Asset.objects.create(key="tse-added-by-someone-else", name="Other", asset_class="Stock", tse_symbol="شپنا")
    _watch(user, "فولاد")
    _hold(user, Asset.objects.get(key="kama_stock"))
    options = client.get("/api/alerts/options/").json()
    keys = {row["key"] for row in options["assets"]}
    assert {"emami_coin", "kama_stock", None} <= keys
    assert not keys & {"house_asset", "swiss_gold_bar_1g", "tse-added-by-someone-else"}
    assert options["companies"] == sorted(["فولاد", "کاما"])

    # A watched company nobody holds becomes a priced asset when an alert is set.
    created = post(client, kind="price_below", symbol="فولاد", threshold="500", threshold_unit="toman")
    assert created["asset"]["tse_symbol"] == "فولاد" and created["asset"]["quote_unit"] == "rial"


# --------------------------------------------------- delivery, failure, retention


def test_a_channel_gets_new_messages_and_a_broken_one_loses_nothing(client, write_prices, monkeypatch):
    sent = []

    def broken(events):
        raise RuntimeError("relay down")

    assert alert_delivery.CHANNELS == ()  # nothing leaves the app today
    monkeypatch.setattr(alert_delivery, "CHANNELS", (broken, sent.extend))
    write_prices({"emami_coin": Decimal("100")})
    post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    assert play(write_prices, "emami_coin", "160", "161") == [1, 0]
    assert [event.alert.kind for event in sent] == ["price_above"]


def test_a_failing_price_check_does_not_silence_filings(client, user, clock, monkeypatch):
    from marketdata.models import WorkflowRun

    _watch(user, "فولاد")
    post(client, kind="filing", symbol="")
    clock(minutes=10)
    _filing("فولاد", NOON + timedelta(minutes=5))
    monkeypatch.setattr(alerts, "check_prices", lambda: 1 / 0)
    assert check_alerts()["filing"] == 1
    assert WorkflowRun.objects.get(workflow="check_alerts").error_code == "price:ZeroDivisionError"


def test_checking_asks_no_provider(client, user, write_prices, monkeypatch):
    import requests

    def refuse(*args, **kwargs):
        raise AssertionError("an alert check made a network request")

    monkeypatch.setattr(requests.Session, "request", refuse)
    write_prices({"emami_coin": Decimal("100")})
    post(client, kind="price_above", asset_key="emami_coin", threshold="150", threshold_unit="toman")
    post(client, kind="daily_move", asset_key="emami_coin", percent="5")
    post(client, kind="filing", symbol="")
    assert play(write_prices, "emami_coin", "160") == [1]


def test_messages_are_bounded_without_reannouncing_a_filing(user, monkeypatch):
    monkeypatch.setattr(alerts, "EVENT_CAP_PER_USER", 2)
    alert = Alert.objects.create(user=user, kind="filing", symbol="")
    now = timezone.now()
    ages = [100, 30, 20, 10, 3, 1, 0]
    for n, days in enumerate(ages):
        event = AlertEvent.objects.create(user=user, alert=alert, filing_id=n)
        AlertEvent.objects.filter(pk=event.pk).update(created_at=now - timedelta(days=days))
    # Over the cap of 2, yet the 3-day-old one stays: its filing is still in sight.
    assert prune_alert_messages() == {"deleted": 4}
    assert list(AlertEvent.objects.order_by("id").values_list("filing_id", flat=True)) == [4, 5, 6]


def test_beat_runs_the_check_every_minute_on_the_live_queue():
    from config.celery import app

    entry = app.conf.beat_schedule["check-alerts-every-minute"]
    assert entry["task"] == check_alerts.name and entry["schedule"] == 60.0
    assert app.conf.beat_schedule["prune-alert-messages-nightly"]["task"] == prune_alert_messages.name
