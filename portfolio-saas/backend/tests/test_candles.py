"""Weekly, monthly and in-day candles: periods, gaps, and never mixing two series."""
import datetime as dt

import pytest
from rest_framework.test import APIClient

from marketdata import ingest, jalali
from marketdata.models import (
    DailyStockHistory,
    GoldCurrencyHistory,
    MarketCandle,
    MarketInstrument,
    RejectedRecord,
    TickSummaryCoverage,
)

pytestmark = pytest.mark.django_db

URL = "/api/explore/candles/{}/"
RAW, ADJUSTED = MarketCandle.UNADJUSTED, MarketCandle.ADJUSTED


@pytest.fixture(autouse=True)
def wednesday(monkeypatch):
    """1405-10-02, a Wednesday: its week ends on Friday 1405-10-04."""
    monkeypatch.setattr(jalali, "_now", lambda: dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc))


@pytest.fixture
def client(make_user):
    client = APIClient()
    client.force_authenticate(user=make_user())
    return client


@pytest.fixture
def repaired(settings):
    """The setting that is switched on once the stored adjusted rows are repaired."""
    settings.ADJUSTED_CANDLE_REBASE = True


def _share(symbol="کاما", category=MarketInstrument.Category.STOCK):
    return MarketInstrument.objects.create(
        source=MarketInstrument.Source.TSETMC, category=category,
        symbol=symbol, name=f"Company {symbol}", eligible=True,
    )


def _day(day, open_, high, low, close, volume=10, *, symbol="کاما", timeframe=RAW):
    MarketCandle.objects.create(
        symbol=symbol, timeframe=timeframe, date_time=day, open_price=open_,
        high_price=high, low_price=low, close_price=close, volume=volume,
    )


def _ohlcv(candle):
    return tuple(candle[key] for key in ("open", "high", "low", "close", "volume"))


def test_signed_out_visitors_and_unknown_symbols_get_nothing(client):
    assert APIClient().get(URL.format("کاما")).status_code == 401
    assert client.get(URL.format("کاما")).status_code == 404


def test_holiday_week_uses_the_days_that_traded_and_an_empty_week_has_no_candle(client):
    _share()
    # Saturday 1405-08-02 week: Monday and Tuesday were holidays.
    _day("1405-08-02", 100, 110, 95, 105, 10)
    _day("1405-08-03", 105, 120, 104, 118, 20)
    _day("1405-08-06", 118, 119, 90, 92, 30)
    # Nothing at all from 08-09 to 08-15; a padded halt day is not a session.
    _day("1405-08-10", None, None, None, 92, 0)
    _day("1405-08-16", 93, 94, 91, 94, 40)

    data = client.get(URL.format("کاما"), {"step": "week"}).data
    assert [(c["jalali_start"], c["jalali_end"]) for c in data["candles"]] == [
        ("1405-08-02", "1405-08-08"), ("1405-08-16", "1405-08-22"),
    ]
    first = data["candles"][0]
    assert _ohlcv(first) == ("100", "120", "90", "92", 60)
    assert (first["sessions"], first["first_session"], first["last_session"], first["finished"]) == (
        3, "1405-08-02", "1405-08-06", True)
    assert (data["unit"], data["series"], data["volume_unit"], data["board"]) == (
        "Rial per share", "unadjusted", "shares", "main")


def test_year_change_with_a_leap_day(client):
    _share()
    _day("1403-12-25", 10, 12, 9, 11)   # Saturday
    _day("1403-12-30", 11, 15, 11, 14)  # Thursday, exists only in a leap year
    _day("1404-01-05", 14, 16, 13, 15)
    _day("1404-12-04", 15, 17, 15, 16)

    months = client.get(URL.format("کاما"), {"step": "month", "days": "all"}).data["candles"]
    assert [(c["jalali_start"], c["jalali_end"], c["volume"]) for c in months] == [
        ("1403-12-01", "1403-12-30", 20),
        ("1404-01-01", "1404-01-31", 10),
        ("1404-12-01", "1404-12-29", 10),
    ]
    weeks = client.get(URL.format("کاما"), {"step": "week", "days": "all"}).data["candles"]
    # One week holds the last days of 1403 and the first of 1404.
    assert (weeks[0]["jalali_start"], weeks[0]["jalali_end"]) == ("1403-12-25", "1404-01-01")
    assert _ohlcv(weeks[0]) == ("10", "15", "9", "14", 20)


def test_running_period_is_marked_unfinished(client):
    _share()
    _day("1405-09-25", 10, 11, 9, 10)
    _day("1405-09-30", 10, 13, 10, 12)
    weeks = client.get(URL.format("کاما"), {"step": "week"}).data
    assert [(c["jalali_start"], c["finished"]) for c in weeks["candles"]] == [
        ("1405-09-21", True), ("1405-09-28", False)]
    assert weeks["stored_through"] == "1405-09-30"
    # Azar ended yesterday, on the 30th.
    month, = client.get(URL.format("کاما"), {"step": "month"}).data["candles"]
    assert (month["jalali_end"], month["finished"]) == ("1405-09-30", True)


def test_first_candle_of_a_window_is_a_whole_period(client):
    _share()
    # 90 days back from today is 1405-07-02; its month starts on the 1st.
    _day("1405-07-01", 10, 11, 9, 10, 7)
    _day("1405-07-04", 10, 12, 8, 11, 5)
    month, = client.get(URL.format("کاما"), {"step": "month", "days": 90}).data["candles"]
    assert month["volume"] == 12


def test_dividend_inside_a_week_keeps_the_two_series_apart(client, repaired):
    _share()
    # 1,000 falls to 800 when a 200 dividend is taken out on Monday.
    for day, raw, adjusted in (("1405-08-02", 1000, 800), ("1405-08-04", 800, 800)):
        _day(day, raw, raw, raw, raw)
        _day(day, adjusted, adjusted, adjusted, adjusted, timeframe=ADJUSTED)
    # The nightly check calls the raw drop a spike; it is the dividend.
    RejectedRecord.objects.create(
        endpoint=f"series:{RAW}", symbol="کاما", date="1405-08-04", reason="series_spike")

    raw = client.get(URL.format("کاما"), {"series": "unadjusted"}).data
    adjusted = client.get(URL.format("کاما"), {"series": "adjusted"}).data
    assert _ohlcv(raw["candles"][0]) == ("1000", "1000", "800", "800", 20)
    assert _ohlcv(adjusted["candles"][0]) == ("800", "800", "800", "800", 20)
    assert (raw["series"], adjusted["series"]) == ("unadjusted", "adjusted")

    # Nothing is kept: a repaired adjusted row shows at once.
    MarketCandle.objects.filter(timeframe=ADJUSTED, date_time="1405-08-02").update(low_price=790)
    assert client.get(URL.format("کاما"), {"series": "adjusted"}).data["candles"][0]["low"] == "790"


def test_refused_and_incomplete_days_are_named(client, repaired):
    _share()
    _day("1405-08-02", None, 110, 95, 105, 10, timeframe=ADJUSTED)
    _day("1405-08-03", 1, 1, 1, 1, 10, timeframe=ADJUSTED)
    RejectedRecord.objects.create(
        endpoint=f"series:{ADJUSTED}", symbol="کاما", date="1405-08-03", reason="series_spike")
    data = client.get(URL.format("کاما"), {"series": "adjusted"}).data
    assert data["left_out_days"] == ["1405-08-03"]
    # The open of the week is unknown, so it is not taken from another price.
    assert _ohlcv(data["candles"][0]) == (None, "110", "95", "105", 10)
    assert data["candles"][0]["incomplete_sessions"] == 1


@pytest.mark.parametrize("step", ["day", "week", "month"])
def test_adjusted_candles_are_held_back_until_the_repair(client, settings, monkeypatch, step):
    _share()
    _day("1405-08-02", 10, 12, 9, 11)
    _day("1405-08-02", 1, 1, 1, 1, timeframe=ADJUSTED)
    ask = {"step": step, "series": "adjusted"}

    settings.ADJUSTED_CANDLE_REBASE = True
    data = client.get(URL.format("کاما"), ask).data
    assert (data["held_back"], len(data["candles"])) == (None, 1)

    settings.ADJUSTED_CANDLE_REBASE = False
    raw = client.get(URL.format("کاما"), {"step": step}).data
    assert (raw["held_back"], len(raw["candles"])) == (None, 1)
    # Not even read.
    monkeypatch.setattr("marketdata.candles.share_sessions", None)
    data = client.get(URL.format("کاما"), ask).data
    assert (data["series"], data["candles"], data["stored_through"]) == ("adjusted", [], None)
    assert "held back" in data["held_back"]


def test_unadjusted_day_in_a_wrong_unit_is_left_out(client):
    _share()
    _day("1405-08-02", 1903, 1903, 1903, 1903)
    _day("1405-08-03", 190, 190, 190, 190)
    RejectedRecord.objects.create(
        endpoint=f"series:{RAW}", symbol="کاما", date="1405-08-03", reason="unit_error")
    data = client.get(URL.format("کاما")).data
    assert (data["candles"][0]["low"], data["left_out_days"]) == ("1903", ["1405-08-03"])


def test_block_board_has_no_adjusted_prices(client, repaired):
    _share()  # a board counts as one only beside its main line
    _share("کاما2")
    _day("1405-08-02", 10, 10, 10, 10, symbol="کاما2", timeframe=ADJUSTED)
    assert client.get(URL.format("کاما2"), {"series": "adjusted"}).status_code == 400


@pytest.mark.parametrize("step", ["day", "week", "month"])
def test_two_quote_sizes_never_share_a_candle(client, step):
    # The feed quoted 10 yen on Saturday and 100 yen after it, both as Toman.
    for day, open_, price in (
        ("1405-08-02", 370, 370), ("1405-08-03", 382, 3820), ("1405-08-04", 3830, 3830),
    ):
        GoldCurrencyHistory.objects.create(
            symbol="JPY", name="ین", unit="تومان", date=day,
            open_price=open_, high_price=price, low_price=price, close_price=price)
    data = client.get(URL.format("JPY"), {"step": step}).data
    assert data["left_out_days"] == ["1405-08-02"]
    first, last = data["candles"][0], data["candles"][-1]
    # Sunday's open is of the other size, so it is unknown.
    assert (first["open"], first["low"], first["incomplete_sessions"]) == (None, "3820", 1)
    assert last["high"] == "3830"


def test_currency_candles_carry_their_unit_and_no_volume(client):
    for day, unit, price in (
        ("1405-08-02", "تومان", 100), ("1405-08-03", "دلار", 1), ("1405-08-04", "تومان", 120),
    ):
        GoldCurrencyHistory.objects.create(
            symbol="USD", name="دلار", unit=unit, date=day,
            open_price=price, high_price=price + 5, low_price=price - 1, close_price=price)
    data = client.get(URL.format("USD")).data
    assert (data["unit"], data["currency"], data["volume_unit"]) == ("Toman", "IRT", None)
    assert _ohlcv(data["candles"][0]) == ("100", "125", "99", "120", None)
    assert data["left_out_days"] == ["1405-08-03"]  # quoted in another unit
    assert client.get(URL.format("USD"), {"series": "adjusted"}).status_code == 400
    assert client.get(URL.format("USD"), {"step": "5m"}).status_code == 404


def _trade(row, time, price, volume, canceled=0):
    return {"row": row, "time": time, "price": price, "volume": volume, "canceled": canceled}


def test_in_day_candles_leave_out_cancelled_trades_and_match_the_day(client):
    _share()
    _share("کاما2")  # the block board: its own symbol, its own trades
    day = "1405-08-02"
    trades = [
        _trade(1, "09:00:05", 100, 10),
        _trade(2, "09:04:59", 104, 5),
        _trade(3, "09:05:00", 103, 5),
        # A cancelled trade is stored twice, both rows marked.
        _trade(4, "09:06:00", 999, 50, 1),
        _trade(4, "09:20:00", 999, 50, 1),
        _trade(5, "10:01:00", 98, 20),
        # Same second: the row number decides which was last.
        _trade(7, "12:29:59", 102, 1),
        _trade(6, "12:29:59", 101, 1),
    ]
    ingest.ingest_transactions("کاما", day, trades)
    ingest.ingest_transactions("کاما2", day, [_trade(1, "09:00:00", 500, 9000)])
    TickSummaryCoverage.objects.create(symbol="کاما")
    DailyStockHistory.objects.create(
        symbol="کاما", date=day, pmax=104, pmin=98, pl=102, tvol=42, tno=6)

    data = client.get(URL.format("کاما"), {"step": "5m"}).data
    assert (data["day"], data["day_stored"], data["stored_days"]) == (day, True, [day])
    assert [(c["start"][11:16], *_ohlcv(c), c["trades"]) for c in data["candles"]] == [
        ("09:00", "100", "104", "100", "104", 15, 2),
        ("09:05", "103", "103", "103", "103", 5, 1),
        ("10:00", "98", "98", "98", "98", 20, 1),
        ("12:25", "101", "102", "101", "102", 2, 2),
    ]
    assert data["daily_check"]["agrees"] is True
    hours = client.get(URL.format("کاما"), {"step": "60m"}).data["candles"]
    assert [c["start"][11:16] for c in hours] == ["09:00", "10:00", "12:00"]
    assert _ohlcv(hours[0]) == ("100", "104", "100", "103", 20)

    block = client.get(URL.format("کاما2"), {"step": "15m"}).data
    assert (block["board"], block["main_symbol"]) == ("block_or_odd_lot", "کاما")
    assert _ohlcv(block["candles"][0]) == ("500", "500", "500", "500", 9000)

    # A re-fetched day is a new cache key, so the kept rows are not served again.
    ingest.ingest_transactions("کاما", day, trades[:2], replace=True)
    again = client.get(URL.format("کاما"), {"step": "5m"}).data
    assert len(again["candles"]) == 1
    assert again["daily_check"]["differs"] == ["low", "close", "volume"]


def test_day_without_stored_trades_returns_no_candles(client):
    _share()
    ingest.ingest_transactions("کاما", "1405-08-02", [_trade(1, "09:00:00", 100, 10)])
    TickSummaryCoverage.objects.create(symbol="کاما")
    data = client.get(URL.format("کاما"), {"step": "15m", "day": "1405-08-03"}).data
    assert (data["day_stored"], data["candles"], data["daily_check"]) == (False, [], None)
    assert data["stored_days"] == ["1405-08-02"]


@pytest.mark.parametrize("params", [
    {"step": "2h"}, {"series": "both"}, {"days": "7"}, {"days": "x"},
    {"step": "day", "days": "all"}, {"step": "5m", "series": "adjusted"},
    {"step": "5m", "day": "1405-13-01"},
])
def test_wrong_questions_are_refused(client, params):
    _share()
    assert client.get(URL.format("کاما"), params).status_code == 400
