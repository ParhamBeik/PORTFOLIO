"""One asset's daily closes, and what a corrected ledger entry did to past totals.

The price screen draws these closes; a correction prices past days with them.
"""
from bisect import bisect_right
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Avg, Min, Q
from django.db.models.functions import TruncDate

from marketdata import jalali
from marketdata.calendars import market_for_asset, session_calendar, sessions_between
from marketdata.currency import holding_value_to_toman, requires_declared_unit, to_toman
from marketdata.jalali import from_gregorian, tehran_day, tehran_midnight
from marketdata.models import (
    DailyStockHistory,
    GoldCurrencyHistory,
    MarketCandle,
    RejectedRecord,
)
from marketdata.provenance import daily_bar_price, toman_rate_kwargs, toman_rate_tables
from portfolio.models import LedgerEntry, Price, Snapshot, USD_QUOTED_KEYS


#: Rejection verdicts covering the two tables this screen reads directly. A day
#: the warehouse already judged bad must not be drawn as a fact; the daily-bar
#: branch gets the same filter for free from `provenance.daily_bar_price`.
_PRICE_HISTORY_REJECTIONS = (
    "stock_candle_unadjusted",
    "stock_candle_adjusted",
    "stock_history_unadjusted",
    "stock_history_adjusted",
    "gold_daily",
)


def _rejected_dates(symbol, since_jalali):
    return set(
        RejectedRecord.objects.disqualifying().filter(
            symbol=symbol,
            date__gte=since_jalali,
            endpoint__in=_PRICE_HISTORY_REJECTIONS,
        ).values_list("date", flat=True)
    )


def _tse_price_history(asset, since_jalali):
    """TSE daily closes, Rial and provider-verbatim like the rest of the table."""

    rejected = _rejected_dates(asset.tse_symbol, since_jalali)

    def candles(timeframe):
        rows = (
            MarketCandle.objects.filter(
                symbol=asset.tse_symbol,
                timeframe=timeframe,
                close_price__gt=0,
                date_time__gte=since_jalali,
            )
            .order_by("date_time")
            .values_list("date_time", "close_price")
        )
        # `date_time` is stored BOTH bare ("1405-05-09") and suffixed with a
        # time, so one session can arrive as two rows; key by day and let the
        # later one win rather than plotting the same close twice.
        return {str(stamp).split()[0]: float(close) for stamp, close in rows}

    # Two unadjusted feeds of the same closes (0 of 190 shared prod days
    # differ by 1%), and each has holes the other fills: the candles for
    # فولاد lacked 18 early and 3 late sessions of a 90-day window, while for
    # فملی it was the daily history that ended 3 sessions early. Merge them,
    # the candle winning a shared day as it always has; the adjusted series is
    # a different price and stays a last resort. A halted or closed day is
    # padded in the daily history with the last price and zero volume and
    # trades (see `calendars.symbol_halt_days`); it printed nothing, so it is
    # not a point.
    daily = {
        day: float(close)
        for day, close in DailyStockHistory.objects.filter(
            Q(tvol__gt=0) | Q(tno__gt=0),
            symbol=asset.tse_symbol, date__gte=since_jalali, pl__gt=0,
        ).values_list("date", "pl")
    }
    for series in ({**daily, **candles(MarketCandle.UNADJUSTED)}, candles(MarketCandle.ADJUSTED)):
        by_day = {day: close for day, close in series.items() if day not in rejected}
        if by_day:
            return (
                [{"date": day, "price": by_day[day]} for day in sorted(by_day)],
                "TSETMC daily close",
            )
    return [], ""


def _brs_price_history(asset, since_jalali):
    """Provider daily closes for a BRS-quoted asset, in Toman.

    The warehouse stores this table provider-verbatim: IRR-quoted symbols were
    converted on ingest, but XAUUSD stays in dollars and BTC in Tether, each
    row carrying its own declared `unit`. Convert at the matching rate of the
    row's OWN date and refuse a row whose unit will not resolve — a foreign
    number drawn on a Toman axis is off by five orders of magnitude, and the
    unit is declared precisely so it never has to be guessed.
    """

    rejected = _rejected_dates(asset.brs_symbol, since_jalali)
    rows = [
        row
        for row in GoldCurrencyHistory.objects.filter(
            symbol=asset.brs_symbol, close_price__gt=0, date__gte=since_jalali
        )
        .order_by("date")
        .values("date", "close_price", "unit")
        if row["date"] not in rejected
    ]
    if rows:
        cash_rates, tether_rates = toman_rate_tables(
            [row["unit"] for row in rows], [row["date"] for row in rows],
        )
        points = []
        for row in rows:
            # An unlabelled row on a foreign-quoted asset is a refusal, not a
            # pass-through: `to_toman` hands an unlabelled number back
            # unchanged, which is right for a Toman quote and catastrophic here.
            if not row["unit"] and requires_declared_unit(asset):
                continue
            price = to_toman(
                asset.brs_symbol,
                row["close_price"],
                row["unit"],
                **toman_rate_kwargs(
                    row["unit"], row["date"], cash_rates, tether_rates,
                ),
            )
            if price > 0:
                points.append({"date": row["date"], "price": float(price)})
        if points:
            return points, "provider daily close"
    # Crypto and commodities have no provider history endpoint, so their only
    # close series is MarketDailyBar -- where `daily_bar_price` is THE reader:
    # it guards the asset class (a coin and a commodity can both be "BTC"),
    # drops rejected days, and resolves the unit at each row's own rate.
    bars = daily_bar_price([asset], since=since_jalali)
    points = [
        {"date": date, "price": float(close)} for _symbol, date, close in bars
    ]
    return points, "daily bar from live snapshots" if points else ""


def _live_price_history(asset, since):
    """One point per day from the recorded ticks, for an asset with no warehouse row.

    `Price` is a two-minute tick table, so a 90-day window is ~65k rows that all
    land on 90 x-values. The mean is taken in the database and one point comes
    back per day, matching what `DailyPriceAverage` records nightly.

    ARCHIVE-tagged rows are excluded for the same reason that rollup excludes
    them: they are the warehouse read back through the live table, so they would
    restate the branch above rather than add anything. Manual marks stay in --
    for a manually valued asset they ARE the series, and nothing else has one.
    """
    ticks = Price.objects.filter(asset=asset, fetched_at__gte=since).exclude(
        source="ARCHIVE"
    )
    if asset.key in USD_QUOTED_KEYS:
        ticks = ticks.filter(price_unit=Price.Unit.IRT, price_unit_verified=True)
    rows = (
        ticks
        .annotate(day=TruncDate("fetched_at"))
        .values("day")
        .annotate(avg_price=Avg(
            "price_foreign" if asset.key in USD_QUOTED_KEYS else "price_iranian"
        ))
        .order_by("day")
    )
    return [
        {"date": row["day"].isoformat(), "price": float(row["avg_price"])}
        for row in rows
    ]


def _to_gregorian_points(points):
    """Jalali-dated warehouse points -> ISO Gregorian, the axis the charts read.

    Every date formatter in the frontend is `new Date(iso)` against an en-GB
    locale, so a Jalali string reaches it as a year-1405 CE date: the whole
    series renders ~621 years early. An unparseable date yields no point rather
    than a wrong one.
    """

    out = []
    for point in points:
        day = jalali.to_gregorian(point["date"])
        if day is not None:
            out.append({"date": day.isoformat(), "price": point["price"]})
    return out


def price_history(asset, since):
    """`(points, source)` for one asset since a datetime, oldest first."""
    since_jalali = from_gregorian(since)
    points, source = [], ""
    if asset.tse_symbol:
        points, source = _tse_price_history(asset, since_jalali)
    elif asset.brs_symbol:
        points, source = _brs_price_history(asset, since_jalali)
    points = _to_gregorian_points(points)
    if not points:
        # `source` is decided HERE and not before the branch: labelling
        # live ticks "TSETMC daily close" is the exact lie this field
        # exists to prevent.
        points = _live_price_history(asset, since)
        source = "recorded daily average" if points else ""
    return points, source


#: How far before the first recorded day to look for a price to carry into it.
CARRY_LOOKBACK_DAYS = 30
#: Sessions a daily close may be carried before the recorded ticks are asked.
CARRY_SESSIONS = 5


def _presence(states):
    """`(day it was moved in or None, [(removed, restored)])` from its revisions.

    Each full revision holds the fields of one earlier state, `updated_at`
    included, so the first state after a change of account, or after a removal,
    carries the time of that change. A removal written before 2026-12-23 carries
    only its own time, so it can end a spell here but not date a move.
    """
    moved = removed = account_id = None
    gaps = []
    for row in states:
        if row.get("updated_at") and "account_id" in row:
            since = tehran_day(datetime.fromisoformat(row["updated_at"]))
            if removed:
                gaps.append((removed, since))
                removed = None
            if account_id not in (None, row["account_id"]):
                moved = since
            account_id = row["account_id"]
        if row.get("removed_at"):
            removed = removed or tehran_day(datetime.fromisoformat(row["removed_at"]))
    return moved, gaps


def _counted_days(entry, states, *, before, since=None):
    """The recorded days whose total provably held the entry, oldest first.

    A nightly total holds what was in the book that night, so an entry is in the
    ones sealed since it was typed. A missed night is rebuilt later from the
    ledger, which then holds the entry on earlier days too; row ids say which
    rebuilt totals were written after it. Anything older is not provable here:
    a `system` opening may stand for a holding of any age. `since` is for an
    operator who knows better.
    """
    rows = Snapshot.objects.filter(
        user_id=entry.account.user_id, account_id=entry.account_id, day__lt=before,
    )
    sealed = Snapshot.objects.filter(is_estimated=False)

    def first_sealed(day):
        return sealed.filter(day__gte=day).aggregate(first=Min("id"))["first"]

    if since is not None:
        rows = rows.filter(day__gte=since)
    else:
        typed = tehran_day(entry.created_at)
        counted = Q(day__gte=typed)
        first = first_sealed(typed)
        if first is not None:
            counted |= Q(
                is_estimated=True, id__gt=first, day__gte=tehran_day(entry.timestamp)
            )
        rows = rows.filter(counted)
    # Rebuilt after the correction: already right.
    corrected = first_sealed(before)
    if corrected is not None:
        rows = rows.exclude(is_estimated=True, id__gt=corrected)
    moved, gaps = _presence(states)
    if moved is not None:
        rows = rows.filter(day__gte=moved)
    for removed, restored in gaps:
        rows = rows.exclude(day__gte=removed, day__lt=restored)
    return list(rows.order_by("day").values_list("day", flat=True))


def _prices_on(asset, days):
    """`[price]`, one per day: the price the recorded total of that day used.

    The daily close, unless it is more than five sessions old. The total was
    counted from live ticks, so when the archive stopped the ticks are the
    better witness. Before the first known price, that first price stands in.
    """
    from .valuation import get_latest_prices

    since = tehran_midnight(days[0] - timedelta(days=CARRY_LOOKBACK_DAYS))
    closes = [(p["date"], p["price"]) for p in price_history(asset, since)[0]]
    market = market_for_asset(asset)
    calendar = session_calendar(
        market, start=from_gregorian(since), end=from_gregorian(days[-1])
    )
    ticks = None

    def last(points, day):
        index = bisect_right(points, day.isoformat(), key=lambda point: point[0])
        return points[index - 1] if index else None

    out = []
    for day in days:
        found = last(closes, day)
        age = found and sessions_between(
            from_gregorian(datetime.fromisoformat(found[0]).date()),
            from_gregorian(day),
            market=market,
            calendar=calendar,
        )
        if found is None or age > CARRY_SESSIONS:
            if ticks is None:
                ticks = [
                    (p["date"], p["price"]) for p in _live_price_history(asset, since)
                ]
                # A hand-priced asset may have been marked once, long before.
                earlier = Price.objects.filter(asset=asset, fetched_at__lt=since)
                newest = earlier.order_by("-fetched_at").values_list(
                    "fetched_at", flat=True
                ).first()
                if newest:
                    ticks = [
                        (p["date"], p["price"])
                        for p in _live_price_history(asset, tehran_midnight(tehran_day(newest)))
                    ]
            found = max(filter(None, (found, last(ticks, day))), default=None)
        if found is None:
            known = closes[:1] + ticks[:1]
            latest = get_latest_prices().get(asset.key)
            if not known and not latest:
                return None
            found = min(known) if known else (None, latest)
        out.append(Decimal(str(found[1])))
    return out


def correction_history(entry, *, states, was, now, at=None, since=None) -> dict[str, str]:
    """`{day: Toman}` a corrected opening moves each recorded daily total by.

    `was` and `now` are `(asset, quantity)`; `states` is the entry's revisions up
    to and including the one being corrected; `at` is when it was corrected
    (default now). A stored total is a photograph of the book as it was
    recorded, so a wrong opening is inside it, and fixing only today's holding
    would draw the correction as a gain or a loss. The photographs stay as they
    are; the difference is kept with the revision and added when the chart is
    read (`correction_shifts`). `_counted_days` decides which days held it.

    Empty when one of the assets has no price at all: half a correction would
    draw a bigger false step than none.
    """
    days = _counted_days(entry, states, before=tehran_day(at), since=since)
    if not days:
        return {}
    shift = dict.fromkeys(days, Decimal("0"))
    for (asset, quantity), sign in ((was, -1), (now, 1)):
        prices = _prices_on(asset, days)
        if prices is None:
            return {}
        for day, price in zip(days, prices):
            shift[day] += sign * holding_value_to_toman(asset, quantity * price)
    return {
        day.isoformat(): str(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        for day, value in shift.items()
    }


def correction_shifts(user, account=None) -> dict[str, Decimal]:
    """`{day: Toman}` to add to the recorded totals of one portfolio, or of all."""
    shifts: dict[str, Decimal] = {}
    # `all_objects`: removing an entry later does not put the wrong asset back
    # into the days it was corrected on.
    rows = LedgerEntry.all_objects.filter(account__user=user).exclude(revisions=[])
    for revisions in rows.values_list("revisions", flat=True):
        for revision in revisions:
            if account is not None and revision.get("account_id") != account.pk:
                continue
            for day, amount in (revision.get("history") or {}).items():
                shifts[day] = shifts.get(day, Decimal("0")) + Decimal(amount)
    return shifts
