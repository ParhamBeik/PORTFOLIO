"""One rule for adjusting share prices, and the re-basing it makes necessary.

The exchange publishes, for every day, the reference price it opened from
(`py`). On an ordinary day that equals the previous official close (`pc`). After
a dividend, a capital raise or a fund unit split it does not, and `py / pc` is
exactly the adjustment. No list of corporate actions is needed.

Checked 2026-12-23 against 88 symbols fetched from the exchange: this rule gives
the same day-to-day move as the candles our old provider adjusted for us on
185,215 of 185,411 pairs, and on 634 of 657 adjustment days. The direct lane
that replaced it scaled by share count only, so it missed every dividend.

An adjusted series is relative to today, so each new event moves EVERY older
row. Inserting only the new days leaves a false cliff where old meets new.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Max

from .calendars import sessions_between
from .integrity import is_secondary_line
from .models import DailyStockHistory, MarketCandle

#: Before this day the exchange often left `py` untouched after a capital raise,
#: so stored rows keep their own shape there and only move as one block.
REFERENCE_RELIABLE_FROM = "1395-01-01"

#: The reference the exchange gives a share on its first day under a new listing.
NOMINAL_REFERENCE = 1000

FIELDS = ("open_price", "high_price", "low_price", "close_price", "volume")


class IncompleteHistory(Exception):
    """The raw history cannot yet say where this symbol's adjustments fall."""


def _adjustment(previous, close, reference) -> float:
    """What one day's reference price does to every earlier price; 1 is nothing.

    A share moved to a new listing opens there from a nominal 1,000 while its
    price carries on: 18,820 -> 1,000 -> 18,928 is not a 95% dividend.
    """
    nominal = reference == NOMINAL_REFERENCE and abs(close / previous - 1) < 0.5
    return 1.0 if reference <= 0 or nominal else reference / previous


def adjustment_factors(days, hidden=()) -> dict:
    """`{day: factor}` from `(day, official_close, reference_price)` rows.

    Multiply a day's raw price by its factor to express it in today's terms.
    Pass EVERY day held, untraded ones too: a skipped day would make an ordinary
    move look like an adjustment. Steps listed in `hidden` (`hidden_steps`) are
    not applied.
    """
    ordered = sorted((d, float(pc), float(py or 0)) for d, pc, py in days if pc and pc > 0)
    factors, factor = {}, 1.0
    for index in range(len(ordered) - 1, -1, -1):
        day, close, reference = ordered[index]
        factors[day] = factor
        if index:
            before, previous = ordered[index - 1][:2]
            if (before, day) not in hidden:
                factor *= _adjustment(previous, close, reference)
    return factors


def hidden_steps(days) -> list:
    """`[(before, after)]` where the reference moved across a missing session.

    With a session missing, an ordinary move on the lost day and a real dividend
    look the same. From 1395 to 1405-10-01 main lines had 8,447 steps: 7 crossed
    a missing session, and 6 of those were a nominal reference, so 1 is left.
    """
    ordered = sorted((d, float(pc), float(py or 0)) for d, pc, py in days if pc and pc > 0)
    return [
        (before, after)
        for (before, previous, _), (after, close, reference) in zip(ordered, ordered[1:])
        if after >= REFERENCE_RELIABLE_FROM
        and abs(_adjustment(previous, close, reference) - 1) > 0.001
        and sessions_between(before, after, market="tse") > 1
    ]


def stored_days(symbol) -> list:
    """`[(day, official close, reference)]` we already hold, to fill a download.

    The exchange's history is not complete on every call: on 2026-12-23 it left
    out 1402-01-07, sent hours earlier, and a 3% market move became an event.
    """
    return list(DailyStockHistory.objects.filter(symbol=symbol).values_list("date", "pc", "py"))


def _differs(stored, wanted) -> bool:
    # The old provider rounded adjusted prices to whole rials.
    stored = float(stored or 0)
    return abs(stored - wanted) > max(0.51, wanted * 0.001)


def stale_candles(symbol, timeframe=MarketCandle.ADJUSTED) -> list:
    """`[(candle, {field: new value})]` for rows that contradict the raw history.

    Reads only stored rows: the raw daily history matched the exchange on
    240,534 of 240,545 last-trade prices. Block and odd-lot boards are left
    alone, because their reference price follows the main line, not their own.
    Raises `IncompleteHistory` when the raw days cannot support an answer.
    """
    if is_secondary_line(symbol):
        return []
    history = {
        row[0]: row[1:]
        for row in DailyStockHistory.objects.filter(symbol=symbol).values_list(
            "date", "pf", "pmax", "pmin", "pl", "pc", "py", "tvol")
    }
    adjusted = timeframe == MarketCandle.ADJUSTED
    candles = MarketCandle.objects.filter(symbol=symbol, timeframe=timeframe)
    if adjusted:
        newest = candles.aggregate(day=Max("date_time"))["day"]
        if newest is None:
            return []
        if not history or newest[:10] > max(history):
            # The two lanes land separately. Without the newest day's reference
            # price we would put its neighbours back on the old base.
            raise IncompleteHistory(f"raw history ends before {newest[:10]}")
        holes = hidden_steps((day, row[4], row[5]) for day, row in history.items())
        if holes:
            raise IncompleteHistory("a session is missing between {} and {}".format(*holes[0]))
    factors = (
        adjustment_factors((day, row[4], row[5]) for day, row in history.items())
        if adjusted else {}
    )
    out, older, block = [], [], None
    for candle in candles.order_by("date_time"):
        day = candle.date_time[:10]
        if adjusted and day < REFERENCE_RELIABLE_FROM:
            older.append(candle)
            continue
        row = history.get(day)
        if row is None or not row[3] or (adjusted and day not in factors):
            continue
        factor = factors[day] if adjusted else 1.0
        opened, high, low, last = (float(value or 0) * factor for value in row[:4])
        if block is None and candle.close_price:
            # Older days follow the first day that can be checked. Its rounding
            # must not count as a move, or every run would scale them again.
            moved = _differs(candle.close_price, last)
            block = last / float(candle.close_price) if moved else 1.0
        volume = row[6] or candle.volume
        if not _differs(candle.close_price, last) and candle.volume == volume:
            continue
        opened, high, low = opened or last, high or last, low or last
        out.append((candle, {
            "open_price": opened, "high_price": max(high, opened, last),
            "low_price": min(low, opened, last), "close_price": last,
            "volume": volume,
        }))
    if older and block not in (None, 1.0):
        for candle in older:
            out.append((candle, {
                field: float(value) * block
                for field in FIELDS[:-1]
                if (value := getattr(candle, field)) is not None
            }))
    return out


@transaction.atomic
def rebase(changes, *, bump=True) -> int:
    """Write what `stale_candles` returned. Callers keep the originals.

    With `bump=False` the caller must call `bump_price_epoch()` when it is done.
    """
    from portfolio.services.returns import bump_price_epoch

    from .ingest import _lineage

    lineage = _lineage()
    rows = []
    for candle, values in changes:
        for field, value in values.items():
            if field != "volume":
                value = Decimal(str(round(value, 4)))
            setattr(candle, field, value)
        for field, value in lineage.items():
            setattr(candle, field, value)
        rows.append(candle)
    MarketCandle.objects.bulk_create(
        rows, batch_size=1000, update_conflicts=True,
        unique_fields=["id"], update_fields=[*FIELDS, *lineage],
    )
    if rows and bump:
        # Rows change in place, so no max id moves; cached returns need the nudge.
        bump_price_epoch()
    return len(rows)
