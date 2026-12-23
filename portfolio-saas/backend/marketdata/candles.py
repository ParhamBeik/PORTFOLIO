"""Weekly, monthly and in-day candles, worked out from stored rows on request.

Nothing here is stored. Adjusted daily rows get rewritten whenever a dividend is
repaired or re-based, so a stored weekly copy would go stale without a sign, and
the longest share (6,402 days) reads and groups in well under 0.1 s.

A candle covers one calendar period and exists only when at least one session in
it does. The week is the Iranian one, Saturday to Friday; the month is Jalali.
"""
from datetime import timedelta
from decimal import Decimal
from statistics import median_low

from django.core.cache import cache
from django.db import connection

from . import jalali
from .currency import (
    RIAL_QUOTE_UNITS,
    TETHER_QUOTE_UNITS,
    TOMAN_QUOTE_UNITS,
    USD_QUOTE_UNITS,
)
from .models import (
    DailyStockHistory,
    GoldCurrencyHistory,
    MarketCandle,
    RejectedRecord,
    StockTransactionTick,
    TickDaySummary,
)
from .provenance import BRS_SERIES_ENDPOINTS

PERIODS = ("day", "week", "month")
#: In-day steps in minutes. All are multiples of 5: only the 5-minute read
#: touches the trades, the others are added up from it.
MINUTES = {"5m": 5, "15m": 15, "60m": 60}
IN_DAY_CACHE_SECONDS = 15 * 60

#: The verdicts that take a day out of each share series.
_SHARE_REJECTIONS = {
    MarketCandle.ADJUSTED: ("stock_candle_adjusted", f"series:{MarketCandle.ADJUSTED}"),
    MarketCandle.UNADJUSTED: ("stock_candle_unadjusted", f"series:{MarketCandle.UNADJUSTED}"),
}
#: The feed changes how much of a currency it quotes without saying so (10 yen,
#: then 100 yen, both "Toman"). No Toman or Rial quote stored here moves this
#: many times inside a month by itself.
QUOTE_SIZE_JUMP = 5


def price_text(value):
    """`Decimal("7660.0000")` -> "7660": the stored number without padding zeros."""
    return None if value is None else format(Decimal(value).normalize(), "f")


def unit_label(unit):
    """The provider's unit word -> (label, currency code). Unknown stays as sent."""
    folded = (unit or "").strip().casefold()
    for known, label in (
        (TOMAN_QUOTE_UNITS, ("Toman", "IRT")),
        (RIAL_QUOTE_UNITS, ("Rial", "IRR")),
        (USD_QUOTE_UNITS, ("US dollar", "USD")),
        (TETHER_QUOTE_UNITS, ("Tether", "USDT")),
    ):
        if folded in known:
            return label
    return (unit or "unknown", None)


def period_bounds(day, step):
    """First and last calendar date (Gregorian) of the period holding `day`."""
    if step == "week":
        start = day - timedelta(days=(day.weekday() - 5) % 7)  # Saturday is 5
        return start, start + timedelta(days=6)
    if step == "month":
        year, month, _ = (int(part) for part in jalali.from_gregorian(day).split("-"))
        following = (year + 1, 1) if month == 12 else (year, month + 1)
        # The day before the next month starts: 29 or 30 for Esfand by itself.
        return (
            jalali.to_gregorian(f"{year:04d}-{month:02d}-01"),
            jalali.to_gregorian(f"{following[0]:04d}-{following[1]:02d}-01") - timedelta(days=1),
        )
    return day, day


def group_sessions(sessions, step, today):
    """Sorted `(jalali_day, open, high, low, close, volume)` rows -> candles.

    A session that traded can lack its open, high or low (the ingest screen
    clears a field it cannot trust). Its close and volume still count. The
    period's open is then unknown if that was the first session, and the
    candle says how many sessions were incomplete.
    """
    periods = {}
    for session in sessions:
        day = jalali.to_gregorian(session[0])
        if day is None:
            continue
        periods.setdefault(period_bounds(day, step), []).append(session)

    candles = []
    for (start, end), rows in periods.items():
        # Only stored highs and lows set the range. Letting opens and closes
        # widen it pulled in wrong opens (yen, 1396: 382 beside a low of 3,720).
        highs = [row[2] for row in rows if row[2] is not None]
        lows = [row[3] for row in rows if row[3] is not None]
        volumes = [row[5] for row in rows if row[5] is not None]
        candles.append({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "jalali_start": jalali.from_gregorian(start),
            "jalali_end": jalali.from_gregorian(end),
            "first_session": rows[0][0],
            "last_session": rows[-1][0],
            "open": price_text(rows[0][1]),
            "high": price_text(max(highs, default=None)),
            "low": price_text(min(lows, default=None)),
            "close": price_text(rows[-1][4]),
            "volume": sum(volumes) if volumes else None,
            "sessions": len(rows),
            "incomplete_sessions": sum(1 for row in rows if None in row[1:5]),
            "finished": end < today,
        })
    return candles


def _positive(price):
    return price if price is not None and price > 0 else None


def _rejected_days(symbol, endpoints, since, but=()):
    rows = RejectedRecord.objects.disqualifying().filter(
        symbol=symbol, endpoint__in=endpoints,
    ).exclude(reason__in=but)
    if since:
        rows = rows.filter(date__gte=since)
    return set(rows.values_list("date", flat=True))


def share_sessions(symbol, timeframe, since, until):
    """One share series, never two mixed -> (sessions, days left out)."""
    rows = MarketCandle.objects.filter(
        symbol=symbol, timeframe=timeframe, close_price__gt=0,
        date_time__lte=f"{until} 23:59:59",
    )
    if since:
        rows = rows.filter(date_time__gte=since)
    # A "spike" in the unadjusted series is a dividend or capital raise, which an
    # unadjusted price is supposed to show. Any other verdict there still counts.
    but = ("series_spike",) if timeframe == MarketCandle.UNADJUSTED else ()
    rejected = _rejected_days(symbol, _SHARE_REJECTIONS[timeframe], since, but)
    sessions, left_out = {}, set()
    for stamp, open_, high, low, close, volume in rows.order_by("date_time").values_list(
        "date_time", "open_price", "high_price", "low_price", "close_price", "volume",
    ):
        day = stamp[:10]
        if not volume and _positive(high) is None:
            continue  # padded: the share did not trade that day
        if day in rejected:
            left_out.add(day)
            continue
        # One day can be stored both bare and with " 00:00:00"; bare sorts first.
        sessions.setdefault(day, (
            day, _positive(open_), _positive(high), _positive(low), close, volume,
        ))
    return list(sessions.values()), sorted(left_out)


def _same_size(price, reference):
    return reference <= price * QUOTE_SIZE_JUMP and price <= reference * QUOTE_SIZE_JUMP


def _one_quote_size(sessions, step):
    """Keep each period to the quote size most of its days use -> (sessions, days left out).

    A kept day can still carry an open, high or low of the other size (yen,
    1396-09-25: open 384, close 3,840). That one price becomes unknown.
    """
    period = "month" if step == "day" else step
    closes = {}
    for row in sessions:
        closes.setdefault(period_bounds(jalali.to_gregorian(row[0]), period), []).append(row[4])
    usual = {bounds: median_low(prices) for bounds, prices in closes.items()}
    kept, left_out = [], []
    for day, open_, high, low, close, volume in sessions:
        if not _same_size(close, usual[period_bounds(jalali.to_gregorian(day), period)]):
            left_out.append(day)
            continue
        prices = (p if p is not None and _same_size(p, close) else None for p in (open_, high, low))
        kept.append((day, *prices, close, volume))
    return kept, left_out


def quote_sessions(symbol, unit, since, until, step):
    """One currency, gold or crypto series in one unit -> (sessions, days left out)."""
    rows = GoldCurrencyHistory.objects.filter(symbol=symbol, date__lte=until, close_price__gt=0)
    if since:
        rows = rows.filter(date__gte=since)
    rejected = _rejected_days(symbol, BRS_SERIES_ENDPOINTS, since)
    sessions, left_out = [], []
    for day, row_unit, open_, high, low, close in rows.order_by("date").values_list(
        "date", "unit", "open_price", "high_price", "low_price", "close_price",
    ):
        if day in rejected or row_unit != unit:
            left_out.append(day)
            continue
        # The feed carries no traded volume for these.
        sessions.append((day, _positive(open_), _positive(high), _positive(low), close, None))
    # Dollar and Tether quotes are coins: always one coin, and a coin can move this much.
    if unit_label(unit)[1] in ("IRT", "IRR"):
        sessions, resized = _one_quote_size(sessions, step)
        left_out = sorted([*left_out, *resized])
    return sessions, left_out


def trade_days(symbol):
    """Days with at least one live trade stored. Reads the per-day summary, never
    the trades: listing days from those unpacks the symbol's whole history."""
    return list(
        TickDaySummary.objects.filter(symbol=symbol, live_ticks__gt=0)
        .order_by("date").values_list("date", flat=True)
    )


def _five_minute_rows(symbol, day):
    """`(minute of day, open, high, low, close, volume, trades)` per 5 minutes.

    Bounded on `ts` as well as `date`, or every chunk is read (`ts_window`).
    Bucketed on the provider's own clock text, not `ts`: some old rows still
    carry a `ts` from an earlier formula.
    """
    since, until = jalali.ts_window(day)
    table = connection.ops.quote_name(StockTransactionTick._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT (substr("time", 1, 2)::int * 60 + substr("time", 4, 2)::int) / 5 * 5 AS bucket,
                   (array_agg(price ORDER BY "time", "row"))[1],
                   max(price), min(price),
                   (array_agg(price ORDER BY "time", "row"))[count(*)],
                   sum(volume)::bigint, count(*)
            FROM {table}
            WHERE symbol = %s AND "date" = %s AND ts >= %s AND ts < %s
              AND NOT canceled AND price > 0 AND "time" ~ '^[0-9]{{2}}:[0-9]{{2}}'
            GROUP BY bucket ORDER BY bucket
            """,
            [symbol, day, since, until],
        )
        return cursor.fetchall()


def in_day_rows(symbol, day):
    """The 5-minute rows, kept briefly: the busiest stored day takes about a second.

    The key carries the day's stored counts, which every trade write recomputes
    in the same transaction, so a re-fetched day is never served from before.
    """
    summary = TickDaySummary.objects.filter(symbol=symbol, date=day).values_list(
        "ticks", "live_ticks", "live_volume",
    ).first()
    if summary is None:
        return _five_minute_rows(symbol, day)
    key = "in-day:v1:{}:{}:{}:{}:{}".format(symbol, day, *summary)
    rows = cache.get(key)
    if rows is None:
        rows = _five_minute_rows(symbol, day)
        cache.set(key, rows, timeout=IN_DAY_CACHE_SECONDS)
    return rows


def group_minutes(rows, day, minutes, now):
    """5-minute rows -> candles of `minutes`, stamped with Tehran wall time."""
    buckets = {}
    for row in rows:
        buckets.setdefault(row[0] // minutes * minutes, []).append(row)
    midnight = jalali.tehran_midnight(day)
    candles = []
    for minute, parts in buckets.items():
        start = midnight.replace(hour=minute // 60, minute=minute % 60)
        end = start + timedelta(minutes=minutes)
        candles.append({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "open": price_text(parts[0][1]),
            "high": price_text(max(part[2] for part in parts)),
            "low": price_text(min(part[3] for part in parts)),
            "close": price_text(parts[-1][4]),
            "volume": sum(part[5] for part in parts),
            "trades": sum(part[6] for part in parts),
            "finished": end <= now,
        })
    return candles


def daily_check(symbol, day, rows):
    """Do the day's trades add up to the day the exchange reported?

    Fetched separately, so a difference means trades are missing or were
    corrected later. It is shown, not hidden. None when there is nothing to compare.
    """
    if not rows:
        return None
    daily = DailyStockHistory.objects.filter(symbol=symbol, date=day).values_list(
        "pmax", "pmin", "pl", "tvol",
    ).first()
    if daily is None:
        return None
    trades = (max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4], sum(r[5] for r in rows))
    names = ("high", "low", "close", "volume")
    return {
        "agrees": trades == daily,
        "differs": [name for name, ours, theirs in zip(names, trades, daily) if ours != theirs],
        "trades": dict(zip(names, [*map(price_text, trades[:3]), trades[3]])),
        "daily": dict(zip(names, [*map(price_text, daily[:3]), daily[3]])),
    }
