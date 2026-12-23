"""Change per holding, the three totals, and the "Today" comparison.

The clock is frozen: every rule here is about which day a price belongs to.
2026-12-16 is a Wednesday, the exchange's last session of that week.
"""
import datetime as dt
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from marketdata.jalali import TEHRAN, from_gregorian
from marketdata.models import (
    CodalAnnouncement,
    CorporateAction,
    GoldCurrencyHistory,
    MarketCandle,
    MarketIndexData,
)
from portfolio.models import Account, Alert, Asset, Holding, Price, Snapshot
from portfolio.services.changes import TREND_POINTS

WEDNESDAY = dt.date(2026, 12, 16)
FRIDAY = dt.date(2026, 12, 18)
SATURDAY = dt.date(2026, 12, 19)
#: Python weekdays the exchange trades: Saturday to Wednesday.
TSE = {5, 6, 0, 1, 2}
#: The coin and euro desks also open on Thursday.
DESKS = TSE | {3}


@pytest.fixture
def at(monkeypatch):
    def freeze(day, hour=11):
        from django.core.cache import cache

        moment = dt.datetime.combine(day, dt.time(hour), tzinfo=TEHRAN).astimezone(dt.timezone.utc)
        monkeypatch.setattr("django.utils.timezone.now", lambda: moment)
        cache.clear()
        return moment

    return freeze


@pytest.fixture
def catalog(asset_catalog):
    for key, symbol in (
        ("gold_18k_gram", "IR_GOLD_18K"), ("emami_coin", "IR_COIN_EMAMI"),
        ("usd_cash", "USD"), ("euro_cash", "EUR"),
    ):
        Asset.objects.filter(key=key).update(brs_symbol=symbol)
    Asset.objects.create(key="foolad", name="Foolad", asset_class="Stock", tse_symbol="فولاد")
    return {a.key: a for a in Asset.objects.all()}


@pytest.fixture
def account(make_user):
    return Account.objects.create(user=make_user(), name="Main")


def days_back(last, count, weekdays):
    day, out = last, []
    while len(out) < count:
        if day.weekday() in weekdays:
            out.append(day)
        day -= dt.timedelta(days=1)
    return out[::-1]


def candles(symbol, days, price):
    """`price(i, day)` with i counting back from the newest day at 0."""
    MarketCandle.objects.bulk_create([
        MarketCandle(symbol=symbol, timeframe="1d_adj", date_time=from_gregorian(day),
                     open_price=1, high_price=1, low_price=1, close_price=price(len(days) - 1 - i, day))
        for i, day in enumerate(days)
    ])


def closes(symbol, days, price):
    GoldCurrencyHistory.objects.bulk_create([
        GoldCurrencyHistory(symbol=symbol, date=from_gregorian(day), unit="تومان",
                            close_price=price(len(days) - 1 - i, day))
        for i, day in enumerate(days)
    ])


def tick(asset, price, moment, source="API"):
    row = Price.objects.create(
        asset=asset, price=price, source=source, price_unit_verified=True,
        price_unit=Price.Unit.IRR if asset.tse_symbol else Price.Unit.IRT,
    )
    Price.objects.filter(pk=row.pk).update(fetched_at=moment)


def hold(account, asset, quantity, **extra):
    return Holding.objects.create(account=account, asset=asset, quantity=quantity, **extra)


def get(user, path="/api/valuation/changes/", **params):
    client = APIClient()
    client.force_authenticate(user=user)
    return client.get(path, params)


def day_of(response, key, period="day"):
    return response.data["assets"][key]["changes"][period]


def effect_of(response, key, period="day"):
    return next(h for h in response.data["holdings"] if h["key"] == key)["effects"][period]


# ------------------------------------------------------------------ units


def test_a_rial_share_and_a_toman_coin_add_up_in_toman(at, catalog, account):
    now = at(WEDNESDAY)
    before = days_back(WEDNESDAY - dt.timedelta(days=1), 30, TSE)
    candles("کاما", before, lambda i, d: 1000)
    closes("IR_COIN_EMAMI", before, lambda i, d: 100_000_000)
    hold(account, catalog["kama_stock"], 10_000)
    hold(account, catalog["emami_coin"], 2)
    tick(catalog["kama_stock"], 1100, now)
    tick(catalog["emami_coin"], 99_000_000, now)

    response = get(account.user)

    assert response.status_code == 200
    # 10,000 shares x 100 Rial = 1,000,000 Rial = 100,000 Toman.
    assert day_of(response, "kama_stock")["change"] == pytest.approx(0.10)
    assert effect_of(response, "kama_stock") == 100_000
    assert day_of(response, "emami_coin")["change"] == pytest.approx(-0.01)
    assert effect_of(response, "emami_coin") == -2_000_000
    day = response.data["totals"]["day"]
    assert day["effect"] == -1_900_000
    # 1,100,000 + 198,000,000 now, so 201,000,000 before.
    assert response.data["total"] == 199_100_000
    assert day["change"] == pytest.approx(-1_900_000 / 201_000_000)
    assert day["missing"] == []


def test_buying_more_is_not_a_gain(at, catalog, account):
    now = at(WEDNESDAY)
    closes("IR_COIN_EMAMI", days_back(WEDNESDAY - dt.timedelta(days=1), 30, TSE), lambda i, d: 100)
    holding = hold(account, catalog["emami_coin"], 1)
    tick(catalog["emami_coin"], 100, now)
    Snapshot.objects.create(user=account.user, account=account, day=WEDNESDAY - dt.timedelta(days=1),
                            total_value_tomans=100)
    assert get(account.user).data["totals"]["day"]["effect"] == 0

    holding.quantity = 50
    holding.save()
    Account.objects.filter(pk=account.pk).update(cash_balance_tomans=10_000)

    data = get(account.user).data
    assert data["total"] == 15_000
    assert data["totals"]["day"]["effect"] == 0


def test_the_effect_of_a_window_uses_the_amount_held_now(at, catalog, account):
    now = at(WEDNESDAY)
    # 30 days back is a Monday: a real session, priced 80.
    closes("IR_COIN_EMAMI", days_back(WEDNESDAY - dt.timedelta(days=1), 60, DESKS),
           lambda i, d: 80 if d <= WEDNESDAY - dt.timedelta(days=30) else 90)
    hold(account, catalog["emami_coin"], 10)
    tick(catalog["emami_coin"], 100, now)

    response = get(account.user)

    assert day_of(response, "emami_coin", "30")["change"] == pytest.approx(0.25)
    assert day_of(response, "emami_coin", "30")["since"] == "2026-11-16"
    assert effect_of(response, "emami_coin", "30") == 200
    # 60 closes reach back about 70 days, so 90 has nothing to compare with.
    assert day_of(response, "emami_coin", "90") == {
        "change": None, "since": None, "reason": "no_history"}
    assert response.data["totals"]["90"]["effect"] is None


# --------------------------------------------------------------- sessions


def test_friday_shows_the_last_session_not_a_flat_day(at, catalog, account):
    at(FRIDAY)
    candles("کاما", days_back(WEDNESDAY, 40, TSE), lambda i, d: 1100 if i == 0 else 1000)
    # The coin desk's last day was Thursday; the dollar prints on Fridays too.
    closes("IR_COIN_EMAMI", days_back(FRIDAY - dt.timedelta(days=1), 40, DESKS),
           lambda i, d: 105 if i == 0 else 100)
    closes("USD", days_back(FRIDAY, 45, set(range(7))), lambda i, d: 50 if i == 0 else 40)
    for key, quantity in (("kama_stock", 100), ("emami_coin", 1), ("usd_cash", 1)):
        hold(account, catalog[key], quantity)
    wednesday = dt.datetime.combine(WEDNESDAY, dt.time(12, 25), tzinfo=TEHRAN)
    friday = dt.datetime.combine(FRIDAY, dt.time(10, 58), tzinfo=TEHRAN)
    tick(catalog["kama_stock"], 1100, wednesday)
    # The loop polls the coin on Friday and is answered with Thursday's price.
    tick(catalog["emami_coin"], 105, friday)
    tick(catalog["usd_cash"], 50, friday)

    response = get(account.user)

    assert day_of(response, "kama_stock")["change"] == pytest.approx(0.10)
    assert response.data["assets"]["kama_stock"]["session"] == "2026-12-16"
    assert day_of(response, "emami_coin")["change"] == pytest.approx(0.05)
    assert response.data["assets"]["emami_coin"]["session"] == "2026-12-17"
    assert day_of(response, "usd_cash")["change"] == pytest.approx(0.25)


def test_an_unmoved_share_is_a_zero_only_once_it_is_known_to_have_traded(at, catalog, account):
    now = at(SATURDAY)
    for symbol in ("کاما", "فولاد"):
        candles(symbol, days_back(WEDNESDAY, 40, TSE), lambda i, d: 1100 if i == 0 else 1000)
    hold(account, catalog["kama_stock"], 100)
    hold(account, catalog["foolad"], 100)
    tick(catalog["kama_stock"], 1100, now)
    tick(catalog["foolad"], 1111, now)  # proof that the exchange is trading

    # Flat and halted look the same from a live price alone.
    response = get(account.user)
    assert day_of(response, "kama_stock")["reason"] == "not_traded"
    assert response.data["totals"]["day"]["missing"] == ["kama_stock"]

    # Its own candle for the day says it traded, flat.
    candles("کاما", [SATURDAY], lambda i, d: 1100)
    response = get(account.user)
    assert day_of(response, "kama_stock") == {
        "change": 0, "since": "2026-12-16", "reason": None}
    assert effect_of(response, "kama_stock") == 0


def test_two_sessions_are_never_shown_as_one_day(at, catalog, account):
    """A hole in one share's archive, or a halt that just ended."""
    now = at(WEDNESDAY)
    sessions = days_back(WEDNESDAY - dt.timedelta(days=1), 40, TSE)
    candles("فولاد", sessions, lambda i, d: 500)
    candles("کاما", sessions[:-1], lambda i, d: 1000)  # Tuesday's close is missing
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["kama_stock"], 1100, now)

    response = get(account.user)

    assert day_of(response, "kama_stock")["reason"] == "price_gap_exceeded"
    assert response.data["totals"]["day"]["missing"] == ["kama_stock"]
    assert day_of(response, "kama_stock", "30")["change"] == pytest.approx(0.10)


def test_a_weekday_holiday_on_which_only_the_dollar_prints(at, catalog, account):
    now = at(WEDNESDAY)
    tuesday = WEDNESDAY - dt.timedelta(days=1)
    desks = days_back(tuesday, 40, DESKS)
    for symbol in ("EUR", "IR_COIN_EMAMI", *(f"FX{i}" for i in range(12))):
        closes(symbol, desks, lambda i, d: 105 if i == 0 else 100)
    # One stray Friday close must not make Friday a euro day.
    closes("EUR", [desks[-1] - dt.timedelta(days=11)], lambda i, d: 100)
    closes("USD", days_back(WEDNESDAY, 45, set(range(7))), lambda i, d: 40)
    hold(account, catalog["euro_cash"], 10)
    tick(catalog["euro_cash"], 105, now)

    response = get(account.user)

    # Tuesday's move, and it says Tuesday. Not a flat Wednesday.
    assert day_of(response, "euro_cash")["change"] == pytest.approx(0.05)
    assert response.data["assets"]["euro_cash"]["session"] == tuesday.isoformat()


def test_a_halted_share_has_no_change_today_and_none_at_all_after_five_sessions(at, catalog, account):
    now = at(SATURDAY)
    sessions = days_back(WEDNESDAY, 320, TSE)
    candles("فولاد", sessions, lambda i, d: 500)
    # Halted since Monday the 14th: Tuesday and Wednesday have no candle, and
    # the live loop still answers with Sunday's price on Saturday.
    candles("کاما", sessions[:-3], lambda i, d: 1100 if i == 0 else 1000)
    hold(account, catalog["foolad"], 100)
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["foolad"], 510, now)
    tick(catalog["kama_stock"], 1100, now)

    response = get(account.user)

    assert day_of(response, "kama_stock") == {
        "change": None, "since": None, "reason": "not_traded"}
    assert effect_of(response, "kama_stock") is None
    assert response.data["totals"]["day"]["missing"] == ["kama_stock"]
    # Four sessions old is still a price, so a year is still a fact.
    assert day_of(response, "kama_stock", "365")["change"] == pytest.approx(0.10)

    MarketCandle.objects.filter(
        symbol="کاما", date_time__gt=from_gregorian(sessions[-8])).delete()
    MarketCandle.objects.filter(
        symbol="کاما", date_time=from_gregorian(sessions[-8])).update(close_price=1100)
    at(SATURDAY)

    response = get(account.user)

    for period in ("day", "30", "90", "365"):
        assert day_of(response, "kama_stock", period)["reason"] == "price_gap_exceeded"
    assert response.data["assets"]["kama_stock"]["trend"][-1] is None


def test_a_hole_in_the_archive_at_the_start_of_a_window_is_not_bridged(at, catalog, account):
    now = at(WEDNESDAY)
    sessions = days_back(WEDNESDAY - dt.timedelta(days=1), 320, TSE)
    candles("فولاد", sessions, lambda i, d: 500)
    target = WEDNESDAY - dt.timedelta(days=90)
    hole = [d for d in sessions if target - dt.timedelta(days=15) < d <= target]
    candles("کاما", [d for d in sessions if d not in hole], lambda i, d: 1000)
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["kama_stock"], 1100, now)

    response = get(account.user)

    assert day_of(response, "kama_stock", "90")["reason"] == "price_gap_exceeded"
    assert day_of(response, "kama_stock", "365")["change"] == pytest.approx(0.10)
    assert None in response.data["assets"]["kama_stock"]["trend"]


# ----------------------------------------------------------- missing prices


def test_a_typed_price_and_a_property_have_no_change(at, catalog, account):
    now = at(WEDNESDAY)
    hold(account, catalog["swiss_gold_bar_1g"], 3)
    hold(account, catalog["house_asset"], 100, area_sqm=100)
    tick(catalog["swiss_gold_bar_1g"], 20_000_000, now, source="manual")

    response = get(account.user)

    assert day_of(response, "swiss_gold_bar_1g")["reason"] == "typed_price"
    assert effect_of(response, "swiss_gold_bar_1g") is None
    assert effect_of(response, "house_asset") is None
    # Unknown, not zero -- and not a gap in the data either.
    assert response.data["totals"]["day"] == {
        "effect": None, "change": None, "missing": [], "causes": []}


def test_a_holding_without_a_price_is_named(at, catalog, account):
    at(WEDNESDAY)
    hold(account, catalog["emami_coin"], 1)

    response = get(account.user)

    assert day_of(response, "emami_coin")["reason"] == "missing_price"
    assert response.data["totals"]["day"]["missing"] == ["emami_coin"]


def test_an_empty_portfolio(at, catalog, account):
    at(WEDNESDAY)

    response = get(account.user)

    assert response.status_code == 200
    assert response.data["holdings"] == []
    assert response.data["totals"]["day"] == {
        "effect": None, "change": None, "missing": [], "causes": []}


def test_a_switched_off_holding_is_in_no_figure(at, catalog, account):
    now = at(WEDNESDAY)
    closes("IR_COIN_EMAMI", days_back(WEDNESDAY - dt.timedelta(days=1), 30, TSE), lambda i, d: 90)
    hold(account, catalog["emami_coin"], 1, is_hidden=True)
    tick(catalog["emami_coin"], 100, now)

    response = get(account.user)

    assert response.data["holdings"] == []
    assert response.data["total"] == 0


# ------------------------------------------------------------ shape and access


def test_the_trend_has_one_point_per_date_and_ends_at_the_price_now(at, catalog, account):
    now = at(WEDNESDAY)
    closes("IR_COIN_EMAMI", days_back(WEDNESDAY - dt.timedelta(days=1), 400, set(range(7))),
           lambda i, d: 1000 - i)
    hold(account, catalog["emami_coin"], 1)
    tick(catalog["emami_coin"], 1000, now)

    data = get(account.user).data
    trend = data["assets"]["emami_coin"]["trend"]

    assert len(trend) == len(data["trend_dates"]) == TREND_POINTS
    assert data["trend_dates"][0] == "2025-12-16" and data["trend_dates"][-1] == "2026-12-16"
    assert trend[-1] == 1000 and trend == sorted(trend) and None not in trend


def test_total_matches_the_valuation_including_cash_and_loans(at, catalog, account):
    from portfolio.models import Liability

    now = at(WEDNESDAY)
    hold(account, catalog["house_asset"], 100, area_sqm=80)
    hold(account, catalog["kama_stock"], 1000)
    tick(catalog["kama_stock"], 2500, now)
    Account.objects.filter(pk=account.pk).update(cash_balance_tomans=7_000)
    Liability.objects.create(account=account, label="Loan", amount_tomans=1_000_000)

    assert get(account.user).data["total"] == get(account.user, "/api/valuation/").data["total"]


def test_another_members_portfolio_is_not_found(at, catalog, account, make_user):
    at(WEDNESDAY)
    hold(account, catalog["emami_coin"], 1)
    stranger = make_user("stranger@test.test")

    assert get(stranger, account=account.pk).status_code == 404
    assert get(stranger, account="x").status_code == 400
    assert get(stranger).data["holdings"] == []
    assert get(stranger, "/api/analytics/benchmarks/", window=1, account=account.pk).status_code == 404
    assert APIClient().get("/api/valuation/changes/").status_code == 401


def test_the_scope_is_one_portfolio(at, catalog, account):
    now = at(WEDNESDAY)
    other = Account.objects.create(user=account.user, name="Other")
    hold(account, catalog["emami_coin"], 1)
    hold(other, catalog["emami_coin"], 5)
    tick(catalog["emami_coin"], 100, now)

    assert [h["value"] for h in get(account.user, account=other.pk).data["holdings"]] == [500]
    assert get(account.user).data["total"] == 600


def test_the_number_of_queries_does_not_grow_with_the_holdings(
    at, catalog, account
):
    from django.core.cache import cache
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    now = at(WEDNESDAY)

    def add(index):
        stock = Asset.objects.create(
            key=f"s{index}", name=f"S{index}", asset_class="Stock", tse_symbol=f"نماد{index}")
        gold = Asset.objects.create(
            key=f"g{index}", name=f"G{index}", asset_class="Gold", brs_symbol=f"G{index}")
        candles(stock.tse_symbol, days_back(WEDNESDAY - dt.timedelta(days=1), 12, TSE), lambda i, d: 1000)
        closes(gold.brs_symbol, days_back(WEDNESDAY - dt.timedelta(days=1), 12, TSE), lambda i, d: 1000)
        for asset in (stock, gold):
            hold(account, asset, 10)
            tick(asset, 1010, now)

    def count():
        cache.clear()
        with CaptureQueriesContext(connection) as queries:
            assert get(account.user).status_code == 200
        return len(queries)

    add(0)
    one = count()
    for index in range(1, 9):
        add(index)
    assert count() == one


# ------------------------------------------------------- why did it move today


def filing(symbol, day, time="18:21:00", title="گزارش"):
    return CodalAnnouncement.objects.create(
        symbol=symbol, title=title, code=title, date_publish=from_gregorian(day),
        time_publish=time, link="https://codal.ir/Reports/x")


def test_the_causes_add_up_to_the_total_and_gold_is_measured_over_the_same_days(at, catalog, account):
    now = at(WEDNESDAY)
    before = days_back(WEDNESDAY - dt.timedelta(days=1), 60, TSE)
    candles("کاما", before, lambda i, d: 1000)
    for symbol in ("IR_COIN_EMAMI", "IR_GOLD_18K", "USD"):
        closes(symbol, before, lambda i, d: 100_000)
    hold(account, catalog["kama_stock"], 10_000)
    hold(account, catalog["emami_coin"], 30)
    hold(account, catalog["usd_cash"], 1)
    tick(catalog["kama_stock"], 1100, now)
    tick(catalog["emami_coin"], 95_000, now)
    tick(catalog["gold_18k_gram"], 98_000, now)  # not held
    tick(catalog["usd_cash"], 100_100, now)

    data = get(account.user).data

    day = data["totals"]["day"]
    assert [(c["class"], c["effect"]) for c in day["causes"]] == [
        ("Gold", -150_000), ("Stock", 100_000), ("Cash", 100)]
    assert sum(c["effect"] for c in day["causes"]) == day["effect"]
    assert day["causes"][0]["change"] == pytest.approx(-0.05)
    assert day["causes"][0]["keys"] == ["emami_coin"]
    # 3,000,000 before, gold fell 2%: 60,000 of the 150,000.
    coin = next(h for h in data["holdings"] if h["key"] == "emami_coin")
    assert coin["beside"]["day"] == {
        "key": "gold_18k_gram", "change": pytest.approx(-0.02), "effect": -60_000}
    assert next(h for h in data["holdings"] if h["key"] == "kama_stock")["beside"] == {}
    # Read for the comparison, not held.
    assert "gold_18k_gram" not in data["assets"]


def test_gold_from_other_days_explains_nothing_and_changes_nothing(at, catalog, account):
    now = at(WEDNESDAY)
    before = days_back(WEDNESDAY - dt.timedelta(days=1), 60, TSE)
    closes("IR_COIN_EMAMI", before, lambda i, d: 95_000 if i == 0 else 100_000)
    closes("IR_GOLD_18K", before, lambda i, d: 100_000)
    hold(account, catalog["emami_coin"], 1)
    tick(catalog["emami_coin"], 95_000, now)  # still Tuesday's price
    alone = get(account.user).data["assets"]
    tick(catalog["gold_18k_gram"], 98_000, now)  # already Wednesday's
    at(WEDNESDAY)  # drops the cached price map

    data = get(account.user).data

    assert data["assets"] == alone
    assert day_of(get(account.user), "emami_coin")["change"] == pytest.approx(-0.05)
    assert "day" not in data["holdings"][0]["beside"]


def test_a_share_brings_its_filings_and_the_days_its_price_was_lowered(at, catalog, account, make_user):
    now = at(WEDNESDAY)
    candles("کاما", days_back(WEDNESDAY - dt.timedelta(days=1), 30, TSE), lambda i, d: 1000)
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["kama_stock"], 900, now)
    filing("کاما", WEDNESDAY - dt.timedelta(days=20), title="old")
    filing("کاما", WEDNESDAY - dt.timedelta(days=5), title="week")
    filing("کاما", WEDNESDAY, time="08:10:00", title="today")
    filing("فولاد", WEDNESDAY, title="not held")
    for symbol, factor in (("کاما", "1.25"), ("فولاد", "2")):
        CorporateAction.objects.create(
            symbol=symbol, date=from_gregorian(WEDNESDAY), factor=Decimal(factor), kind="dividend")

    companies = get(account.user).data["companies"]

    assert list(companies) == ["kama_stock"]
    kama = companies["kama_stock"]
    assert [(f["title"], f["date"], f["time"], f["new"]) for f in kama["filings"]] == [
        ("today", "2026-12-16", "08:10", True), ("week", "2026-12-11", "18:21", False)]
    assert kama["filings"][0]["link"].startswith("https://codal.ir/")
    assert kama["adjusted_on"] == ["2026-12-16"]
    assert kama["alerted"] is False

    # Someone else's alert, a paused one and one for another company do not count.
    Alert.objects.create(user=make_user("other@test.test"), kind="filing")
    mine = Alert.objects.create(user=account.user, kind="filing", is_active=False)
    Alert.objects.create(user=account.user, kind="filing", symbol="فولاد")
    assert get(account.user).data["companies"]["kama_stock"]["alerted"] is False
    Alert.objects.filter(pk=mine.pk).update(is_active=True)
    assert get(account.user).data["companies"]["kama_stock"]["alerted"] is True


# ------------------------------------------------------------- three totals


def test_the_three_totals_do_not_depend_on_the_basis(at, catalog, account):
    now = at(WEDNESDAY)
    hold(account, catalog["emami_coin"], 2)
    tick(catalog["emami_coin"], 60_000_000, now)
    tick(catalog["usd_cash"], 100_000, now)
    tick(catalog["euro_cash"], 120_000, now)

    toman = get(account.user, "/api/valuation/").data
    dollar = get(account.user, "/api/valuation/", basis="usd_denominated", account=account.pk).data

    expected = {"toman": Decimal("120000000"), "usd": Decimal("1200"), "eur": Decimal("1000")}
    assert toman["totals"] == expected == dollar["totals"]
    assert toman["total"] == expected["toman"] and dollar["total"] == expected["usd"]
    assert toman["total_eur"] == dollar["total_eur"] == expected["eur"]
    real = get(account.user, "/api/valuation/", basis="real_toman").data
    assert real["totals"] == expected
    one = get(account.user, f"/api/accounts/{account.pk}/valuation/").data
    assert one["totals"] == expected


def test_a_missing_euro_rate_is_missing_not_zero(at, catalog, account):
    now = at(WEDNESDAY)
    hold(account, catalog["emami_coin"], 2)
    tick(catalog["emami_coin"], 60_000_000, now)
    tick(catalog["usd_cash"], 100_000, now)

    data = get(account.user, "/api/valuation/").data

    assert "total_eur" not in data
    assert data["totals"] == {"toman": 120_000_000, "usd": 1200, "eur": None}


# ------------------------------------------------------------- market lines


def _market(now, last):
    for symbol, step in (("IR_GOLD_18K", 1.001), ("IR_COIN_EMAMI", 1.002), ("USD", 1.0005), ("EUR", 1.0007)):
        closes(symbol, days_back(last, 400, set(range(7))),
               lambda i, d, step=step: round(100_000 * step ** -i, 4))
    days = days_back(last, 300, TSE)
    candles("کاما", days, lambda i, d: round(5000 * 1.003 ** -i, 4))
    MarketIndexData.objects.bulk_create([
        MarketIndexData(date=from_gregorian(day), time="12:30:00", index_overall=4_000_000 * 1.0008 ** i)
        for i, day in enumerate(days)
    ])


@pytest.mark.parametrize("window", [30, 90, 365])
def test_gold_and_euro_lines_are_drawn_in_every_window(at, catalog, account, window):
    now = at(WEDNESDAY, hour=20)
    _market(now, WEDNESDAY)
    # A share holder: 30 days is ~21 sessions, which used to drop every line.
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["kama_stock"], 5000, now)

    data = get(account.user, "/api/analytics/benchmarks/", window=window).data

    assert data["unavailable"] == []
    assert set(data["labels"]) == {
        "portfolio", "gold_18k_gram", "emami_coin", "usd_cash", "euro_cash", "tse_index"}
    last = data["series"][-1]
    assert last["emami_coin"] > last["gold_18k_gram"] > last["euro_cash"] > last["usd_cash"] > 100


def test_all_runs_from_the_day_tracking_began_and_keeps_every_line(at, catalog, account):
    now = at(WEDNESDAY, hour=20)
    _market(now, WEDNESDAY)
    Account.objects.filter(pk=account.pk).update(tracking_started_at=now - dt.timedelta(days=140))
    hold(account, catalog["kama_stock"], 100)
    tick(catalog["kama_stock"], 5000, now)

    data = get(account.user, "/api/analytics/benchmarks/", window="all").data

    assert data["requested_window_days"] == 140
    assert data["unavailable"] == []


def test_a_line_that_starts_late_is_left_out_not_compared(at, catalog, account):
    now = at(WEDNESDAY, hour=20)
    _market(now, WEDNESDAY)
    GoldCurrencyHistory.objects.filter(
        symbol="EUR", date__lt=from_gregorian(WEDNESDAY - dt.timedelta(days=60))).delete()
    hold(account, catalog["emami_coin"], 1)
    tick(catalog["emami_coin"], 100_000, now)

    data = get(account.user, "/api/analytics/benchmarks/", window=365).data

    assert "euro_cash" not in data["labels"]
    assert [row["key"] for row in data["unavailable"]] == ["euro_cash"]


def test_today_compares_each_last_close_with_the_price_now(at, catalog, account):
    now = at(WEDNESDAY)
    _market(now, WEDNESDAY - dt.timedelta(days=1))
    MarketIndexData.objects.create(date=from_gregorian(WEDNESDAY), time="11:00:00",
                                   index_overall=4_000_000 * 1.0008 ** 299 * 1.01)
    hold(account, catalog["kama_stock"], 1000)
    hold(account, catalog["house_asset"], 100)
    tick(catalog["kama_stock"], 5100, now)
    tick(catalog["gold_18k_gram"], 101_000, now)
    tick(catalog["emami_coin"], 99_000, now)
    tick(catalog["usd_cash"], 100_500, now)

    data = get(account.user, "/api/analytics/benchmarks/", window=1).data
    first, last = data["series"]

    assert set(first.values()) == {"last_close", 100.0}
    assert last["portfolio"] == pytest.approx(102)  # the property is not in it
    assert last["gold_18k_gram"] == pytest.approx(101)
    assert last["emami_coin"] == pytest.approx(99)
    assert last["tse_index"] == pytest.approx(101)
    assert data["sessions"]["portfolio"] == "2026-12-16"
    # The euro has no price now, so it has no line -- not a flat one.
    assert data["unavailable"] == [{"key": "euro_cash", "label": "Euro", "reason": "missing_price"}]
    changes = get(account.user).data
    assert changes["assets"]["kama_stock"]["changes"]["day"]["change"] == pytest.approx(0.02)


def test_today_without_a_market_holding_draws_nothing(at, catalog, account):
    at(WEDNESDAY)
    hold(account, catalog["house_asset"], 100)

    data = get(account.user, "/api/analytics/benchmarks/", window=1).data

    assert data["series"] == [] and data["data_window"] is None
