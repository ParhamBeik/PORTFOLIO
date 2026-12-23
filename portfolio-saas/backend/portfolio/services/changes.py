"""How much each holding moved: over the last session, 30, 90 and 365 days.

One answer read by the worth bar, the map, the effects list, the holdings table
and the "Today" comparison, so those five cannot disagree.

Three rules decide every number here:

* A change compares two prices of one unit: the price the valuation uses now,
  and a warehouse close. Both are Rial for a TSE share and Toman for the rest.
  Only the value is money, and it is converted once (`holding_value_to_toman`).
* "Day" is the last SESSION a price belongs to against the close before it, not
  now against yesterday. On a Friday a share shows Wednesday's move.
* A price older than MAX_FORWARD_FILL_SESSIONS sessions is not evidence. The
  change is then None with a reason, never zero.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.utils import timezone

from marketdata.calendars import (
    candle_close_qs,
    gold_currency_quoting_days,
    market_for_asset,
    session_calendar,
    sessions_between,
)
from marketdata.jalali import from_gregorian, tehran_day, to_gregorian
from marketdata.models import CorporateAction, GoldCurrencyHistory
from marketdata.provenance import (
    PRICE_SERIES_ENDPOINTS,
    daily_bar_price,
    rejected_pairs,
    toman_rate_tables,
)
from portfolio.models import (
    Alert,
    Asset,
    Holding,
    Liability,
    Price,
    USD_QUOTED_KEYS,
    newest_prices,
    positive_price_q,
)

from .alerts import recent_filings
from .valuation import (
    MAX_FORWARD_FILL_SESSIONS,
    _brs_close_toman,
    _foreign_brs_symbols,
    _q,
    asset_value,
    get_latest_prices,
)

#: Period name -> calendar days back. "day" has none: it is the last session.
PERIODS = {"day": None, "30": 30, "90": 90, "365": 365}
TREND_DAYS = 365
TREND_POINTS = 28
#: Older closes are read so the first trend point can still be carried forward.
_LOOKBACK_DAYS = TREND_DAYS + 45
#: How far back an asset's own closes say which weekdays it prints on.
_WEEKDAY_WINDOW_DAYS = 42

#: Reasons a change is missing. The page has a sentence for each.
TYPED = "typed_price"
NO_PRICE = "missing_price"
NO_HISTORY = "no_history"
GAP = "price_gap_exceeded"
NOT_TRADED = "not_traded"


def _closes(assets, since) -> dict:
    """`{asset key: {jalali day: close}}`, in the unit the live price uses."""
    out: dict[str, dict] = {asset.key: {} for asset in assets}
    stocks = {a.tse_symbol: a.key for a in assets if a.tse_symbol}
    quoted = {a.brs_symbol: a.key for a in assets if a.brs_symbol and not a.tse_symbol}
    rejected = rejected_pairs([*stocks, *quoted], PRICE_SERIES_ENDPOINTS, since=since)

    if stocks:
        rows = candle_close_qs(list(stocks), since=since).order_by("symbol", "date_time", "-id")
        for symbol, stamp, close in rows.values_list("symbol", "date_time", "close_price"):
            day = str(stamp)[:10]
            if (symbol, day) not in rejected:
                out[stocks[symbol]][day] = _q(close)
    if quoted:
        rows = list(
            GoldCurrencyHistory.objects.filter(
                symbol__in=list(quoted), date__gte=since, close_price__gt=0
            ).values_list("symbol", "date", "close_price", "unit")
        )
        cash, tether = toman_rate_tables([r[3] for r in rows], [r[1] for r in rows])
        foreign = _foreign_brs_symbols(assets)
        for symbol, day, close, unit in rows:
            if (symbol, day) in rejected:
                continue
            price = _brs_close_toman(symbol, day, close, unit, foreign, cash, tether)
            if price > 0:
                out[quoted[symbol]][day] = price
    # Crypto, commodities and ETF NAV: their only close series. Never over a close
    # one of the two tables above already has.
    for symbol, day, price in daily_bar_price(assets, since=since):
        key = stocks.get(symbol) or quoted.get(symbol)
        if key:
            out[key].setdefault(day, _q(price))
    return out


class _Sessions:
    """The two market calendars, each read once."""

    def __init__(self, assets, since, today):
        self.today = today
        self.calendars = {
            market: session_calendar(market, start=since, end=today)
            for market in {market_for_asset(a) for a in assets}
        }
        #: Days most of the market held a session. The gold calendar above also
        #: has the Fridays on which only the dollar prints; those are not
        #: sessions the euro missed. Empty when the feed is too thin to judge.
        self.full = {
            market: gold_currency_quoting_days(
                start=from_gregorian(to_gregorian(today) - timedelta(days=60)), end=today
            ) if market == "gold_currency" else set(days)
            for market, days in self.calendars.items()
        }

    def skipped(self, asset, days, base, session) -> bool:
        """Whether the market traded between two closes this asset has.

        Then the move from one to the other covers more than one session: a
        hole in the archive, or a halt that just ended. Not "today" either way.
        """
        market = market_for_asset(asset)
        between = [d for d in self.full[market] if base < d < session]
        return any(market == "tse" or _usual(days, d) for d in between)

    def between(self, asset, first, last):
        return sessions_between(first, last, calendar=self.calendars[market_for_asset(asset)])

    def fresh(self, asset, first, last):
        return self.between(asset, first, last) <= MAX_FORWARD_FILL_SESSIONS


def _usual_weekdays(days, before):
    """Weekdays an asset normally has a close on, or None when it is too new to say.

    One stray print does not make a Friday a trading day for the euro.
    """
    floor = from_gregorian(to_gregorian(before) - timedelta(days=_WEEKDAY_WINDOW_DAYS))
    recent = [to_gregorian(d) for d in days[bisect_left(days, floor):] if d <= before]
    if len(recent) < 10:
        return None
    counts = Counter(d.weekday() for d in recent if d)
    return {weekday for weekday, n in counts.items() if n * 3 >= max(counts.values())}


def _usual(days, day) -> bool:
    weekdays = _usual_weekdays(days, day)
    return weekdays is None or to_gregorian(day).weekday() in weekdays


def _same_price(a, b) -> bool:
    """Equal up to storage: a live tick keeps whole units, a close may not."""
    return abs(a - b) <= min(Decimal("0.5"), b * Decimal("0.0005"))


def _now_sessions(assets, prices, ticks, closes) -> dict:
    """`{asset key: jalali day}` the current price belongs to, or a reason.

    A live tick proves the price was read that day, not that anything traded: a
    halted share and a shut exchange both answer with the last price. So a price
    that still equals the last close belongs to that close, until a close of its
    own says it traded flat.
    """
    found = {}
    for asset in assets:
        price = _q(prices.get(asset.key))
        tick = ticks.get(asset.pk)
        if price <= 0:
            found[asset.key] = (None, NO_PRICE)
            continue
        if asset.is_manual or (tick is not None and tick.source.lower() == "manual"):
            found[asset.key] = (None, TYPED)
            continue
        days = sorted(closes[asset.key])
        last = days[-1] if days else None
        at_close = last is not None and _same_price(price, closes[asset.key][last])
        if tick is None or _q(tick.price) != price:
            # The valuation replaced the tick with an archive close.
            found[asset.key] = (last, None) if at_close else (None, NO_HISTORY)
            continue
        live = from_gregorian(tehran_day(tick.fetched_at))
        # The live loop asks for coins and the euro on a Friday too, and is
        # answered with Thursday's price. The tick is new; the price is not.
        settled = last is not None and (at_close or (live > last and not _usual(days, live)))
        found[asset.key] = (last if settled else live, None)
    return found


def _last_at(days, target):
    index = bisect_right(days, target)
    return days[index - 1] if index else None


def _iso(jalali_day):
    day = to_gregorian(jalali_day) if jalali_day else None
    return day.isoformat() if day else None


def asset_changes(assets, prices=None, beside=()) -> dict:
    """`{key: {"session", "trend", "changes": {period: {...}}}}` for market assets.

    `beside` are measured in the same reads but are no evidence for the others:
    naming the gold price next to a coin must not change what the coin did.
    The number of queries does not depend on how many assets are passed.
    """
    asked = {a.pk: a for a in assets}
    assets = [a for a in {**{a.pk: a for a in beside}, **asked}.values() if not a.is_house]
    prices = prices if prices is not None else get_latest_prices()
    today_date = tehran_day()
    today = from_gregorian(today_date)
    since = from_gregorian(today_date - timedelta(days=_LOOKBACK_DAYS))
    if not assets:
        return {}

    closes = _closes(assets, since)
    sessions = _Sessions(assets, since, today)
    ticks = {
        row.asset_id: row
        for row in newest_prices(positive_price_q(), [a.pk for a in assets])
        .select_related("asset")
        # An old foreign-seed tick has no trustworthy unit; the valuation
        # refuses it too.
        if row.asset.key not in USD_QUOTED_KEYS
        or (row.price_unit == Price.Unit.IRT and row.price_unit_verified)
    }
    now = _now_sessions(assets, prices, ticks, closes)

    # Every day each market is known to have traded: a price from before the
    # newest one did not trade in it.
    traded = {market: set(days) for market, days in sessions.full.items()}
    for asset in assets:
        if now[asset.key][0] and asset.pk in asked:
            traded[market_for_asset(asset)].add(now[asset.key][0])

    out = {}
    for asset in assets:
        session, reason = now[asset.key]
        if session and not sessions.fresh(asset, session, today):
            reason = GAP
        price = _q(prices.get(asset.key))
        days = sorted(closes[asset.key])
        changes = {}
        for period, back in PERIODS.items():
            if reason:
                changes[period] = _missing(reason)
            elif back is None and any(
                day > session and (asset.tse_symbol or _usual(days, day))
                for day in traded[market_for_asset(asset)]
            ):
                changes[period] = _missing(NOT_TRADED)
            else:
                if back is None:
                    index = bisect_left(days, session)
                    base, target = (days[index - 1] if index else None), session
                else:
                    target = from_gregorian(today_date - timedelta(days=back))
                    base = _last_at(days, target)
                if base is None:
                    changes[period] = _missing(NO_HISTORY)
                elif not sessions.fresh(asset, base, target) or (
                    back is None and sessions.skipped(asset, days, base, session)
                ):
                    changes[period] = _missing(GAP)
                else:
                    before = closes[asset.key][base]
                    changes[period] = {
                        "change": price / before - 1, "since": _iso(base), "reason": None,
                    }
        out[asset.key] = {
            "session": _iso(session) if not reason else None,
            "trend": _trend(asset, closes[asset.key], days, sessions, today_date,
                            None if reason else price),
            "changes": changes,
        }
    return out


def _missing(reason):
    return {"change": None, "since": None, "reason": reason}


def trend_dates(today: date) -> list[date]:
    """The evenly spaced days a trend is drawn on, oldest first, ending today."""
    return [
        today - timedelta(days=round(TREND_DAYS * (TREND_POINTS - 1 - i) / (TREND_POINTS - 1)))
        for i in range(TREND_POINTS)
    ]


def _trend(asset, closes, days, sessions, today_date, price):
    points = []
    for day in trend_dates(today_date)[:-1]:
        target = from_gregorian(day)
        base = _last_at(days, target)
        usable = base is not None and sessions.fresh(asset, base, target)
        points.append(float(closes[base]) if usable else None)
    return [*points, float(price) if price else None]


def _whole(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _measured_against(asset):
    """The stored price that carries part of this asset's move, or None.

    A coin is gold and an 18k gram is gold priced in dollars. Nothing else here
    has a price of ours that is part of its own.
    """
    if asset.brs_symbol.startswith("IR_COIN_"):
        return "gold_18k_gram"
    return "usd_cash" if asset.key == "gold_18k_gram" else None


def _beside(asset, value, measured) -> dict:
    """`{period: {"key", "change", "effect"}}`: what the price it is measured
    against did between the very same two sessions, and what that move alone
    would have done to this holding. Left out when the days differ."""
    key = _measured_against(asset)
    mine, other = measured[asset.key], measured.get(key)
    if value is None or other is None or mine["session"] != other["session"]:
        return {}
    out = {}
    for period, row in mine["changes"].items():
        change, theirs = row["change"], other["changes"][period]
        if change is None or theirs["change"] is None or row["since"] != theirs["since"]:
            continue
        out[period] = {
            "key": key,
            "change": float(theirs["change"]),
            "effect": _whole(value / (1 + change) * theirs["change"]),
        }
    return out


def _causes(items, classes, period) -> list[dict]:
    """The period's effect by asset type, largest first. It adds up to the total."""
    groups = {}
    for item in items:
        effect = item["effects"][period]
        if effect is None:
            continue
        group = groups.setdefault(classes[item["key"]], {"effect": 0, "before": 0, "keys": set()})
        group["effect"] += effect
        group["before"] += item["value"] - effect
        group["keys"].add(item["key"])
    return sorted(
        ({
            "class": name,
            "effect": group["effect"],
            "change": group["effect"] / group["before"] if group["before"] > 0 else None,
            "keys": sorted(group["keys"]),
        } for name, group in groups.items()),
        key=lambda row: (-abs(row["effect"]), row["class"]),
    )


def _companies(user, holdings) -> dict:
    """`{asset key: {...}}` for each listed share held: its filings of the last
    week, newest first, the days the exchange lowered its price for a dividend or
    a capital increase, and whether an alert already tells this person.

    `CorporateAction.kind` is not passed on: it is read from the nearest filing
    and calls some capital increases a dividend. The day is what is proven.
    """
    symbols = {h.asset.tse_symbol: h.asset.key for h in holdings
               if h.asset.tse_symbol and h.quantity_atomic > 0}
    if not symbols:
        return {}
    today = tehran_day()
    filings = recent_filings(symbols, fields=("title", "link"))
    adjusted = {}
    for symbol, day in CorporateAction.objects.filter(
        symbol__in=symbols, factor__gt=1,
        date__gte=from_gregorian(today - timedelta(days=_LOOKBACK_DAYS)),
    ).order_by("date").values_list("symbol", "date"):
        adjusted.setdefault(symbol, []).append(_iso(day))
    # A blank symbol is the alert for every company held or watched.
    told = set(Alert.objects.filter(
        user=user, kind=Alert.Kind.FILING, is_active=True).values_list("symbol", flat=True))
    yesterday = (today - timedelta(days=1)).isoformat()
    return {
        key: {
            "filings": [
                {
                    "id": f["id"], "title": f["title"], "link": f["link"],
                    "date": _iso(f["date_publish"]), "time": f["time_publish"][:5],
                    "new": _iso(f["date_publish"]) >= yesterday,
                }
                for f in sorted(filings.get(symbol, ()), key=lambda f: f["published"], reverse=True)
            ],
            "adjusted_on": adjusted.get(symbol, []),
            "alerted": "" in told or symbol in told,
        }
        for symbol, key in symbols.items()
    }


def holding_changes(user, account=None, *, explain=False) -> dict:
    """The change and the Toman effect of every counted holding, per period.

    The effect is `value - value / (1 + change)`: what prices did to the amount
    held NOW. Buying more changes both terms alike, so it never reads as a gain,
    and neither does money paid in. Toman only, whatever basis a page shows.

    `explain` adds what stands beside a move: its causes by asset type, the gold
    or dollar price a holding is measured against, and the companies' filings.
    """
    accounts = [account] if account is not None else list(user.accounts.all())
    # Same visibility rule as `value_account`: a switched-off holding counts in
    # no figure, and takes the debt secured on it along.
    rows = list(Holding.objects.filter(account__in=accounts).select_related("asset"))
    hidden = {(h.account_id, h.asset_id) for h in rows if h.is_hidden}
    holdings = [h for h in rows if not h.is_hidden]
    debts = [
        debt for debt in Liability.objects.filter(account__in=accounts)
        if (debt.account_id, debt.asset_id) not in hidden
    ]
    prices = get_latest_prices()
    held = {h.asset.key: h.asset for h in holdings}
    against = {_measured_against(a) for a in held.values()} - {None} if explain else ()
    measured = asset_changes(
        held.values(), prices,
        beside=Asset.objects.filter(key__in=against, is_active=True) if against else (),
    )
    assets = {key: row for key, row in measured.items() if key in held}

    items, total = [], Decimal("0")
    for holding in holdings:
        asset = holding.asset
        price = prices.get(asset.key)
        priced = asset.is_house or _q(price) > 0
        value = asset_value(holding, price) if priced else None
        total += value or 0
        changes = assets[asset.key]["changes"] if not asset.is_house else {
            # Its price is a typed mark. When it was last typed is not when it moved.
            period: _missing(TYPED) for period in PERIODS
        }
        effects = {}
        for period, row in changes.items():
            change = row["change"]
            effects[period] = (
                None if change is None or value is None
                else _whole(value - value / (1 + change))
            )
        items.append({
            "account_id": holding.account_id,
            "key": asset.key,
            "value": _whole(value) if value is not None else None,
            "effects": effects,
        })
        if explain:
            items[-1]["beside"] = {} if asset.is_house else _beside(asset, value, measured)
    total += sum((a.cash_balance_tomans or Decimal("0") for a in accounts), Decimal("0"))
    total -= sum((d.outstanding_tomans() for d in debts), Decimal("0"))

    is_typed = {
        h.asset.key for h in holdings
        if h.asset.is_house or assets[h.asset.key]["changes"]["day"]["reason"] == TYPED
    }
    totals = {}
    for period in PERIODS:
        known = [i["effects"][period] for i in items if i["effects"][period] is not None]
        effect = sum(known) if known else None
        before = total - effect if effect is not None else None
        totals[period] = {
            "effect": effect,
            # Of the whole net worth, the figure this stands beside in the bar.
            "change": effect / before if before and before > 0 else None,
            # Market holdings the sum could not count. A typed price has no
            # daily move to miss, so it is not one of them.
            "missing": sorted({
                i["key"] for i in items
                if i["effects"][period] is None and i["key"] not in is_typed
            }),
        }
        if explain:
            classes = {key: asset.asset_class for key, asset in held.items()}
            totals[period]["causes"] = _causes(items, classes, period)
    return {
        **({"companies": _companies(user, holdings)} if explain else {}),
        "basis": "nominal_toman",
        "computed_at": timezone.now().isoformat(),
        "total": _whole(total),
        "periods": list(PERIODS),
        "trend_dates": [day.isoformat() for day in trend_dates(tehran_day())],
        "assets": {key: _floats(row) for key, row in assets.items()},
        "holdings": items,
        "totals": {
            period: {**row, "change": _float(row["change"])} for period, row in totals.items()
        },
    }


def last_session_comparison(user, account, benchmark_keys) -> dict:
    """`{key: {"change", "since", "session", "reason"}}`: you and each market line.

    "portfolio" is the holdings with a market price only, at today's amounts: no
    property, no typed price, no cash, no loans -- what the longer lines of the
    same chart measure. Every line runs from its own market's last close to its
    price now, so on a Friday a share line is Wednesday's and says so.
    """
    mine = holding_changes(user, account)
    counted = [h for h in mine["holdings"] if h["effects"]["day"] is not None]
    effect = sum(h["effects"]["day"] for h in counted)
    before = sum(h["value"] for h in counted) - effect
    held = [mine["assets"][h["key"]] for h in counted]
    lines = {"portfolio": {
        "change": effect / before if before > 0 else None,
        "since": min((a["changes"]["day"]["since"] for a in held), default=None),
        "session": max((a["session"] for a in held), default=None),
        "reason": None if before > 0 else NO_HISTORY,
        "missing": mine["totals"]["day"]["missing"],
    }}
    found = asset_changes(Asset.objects.filter(key__in=benchmark_keys, is_active=True))
    for key in benchmark_keys:
        row = found.get(key)
        lines[key] = {
            **(_floats(row)["changes"]["day"] if row else _missing(NO_PRICE)),
            "session": row["session"] if row else None,
        }
    lines["tse_index"] = _index_day_change()
    return lines


def _index_day_change() -> dict:
    """The exchange index's last session against the one before it."""
    from .diagnostics import _index_daily_closes

    if not settings.HISTORICAL_BENCHMARK_ENABLED:
        return {**_missing(NO_HISTORY), "session": None}
    today_date = tehran_day()
    today = from_gregorian(today_date)
    since = from_gregorian(today_date - timedelta(days=45))
    series = _index_daily_closes(since, today)
    calendar = session_calendar("tse", start=since, end=today)
    points = [] if series is None else [
        (from_gregorian(stamp), float(value))
        for stamp, value in series.items() if value and value > 0
    ]
    # Polled on a holiday the exchange answers with its last value.
    while len(points) > 1 and points[-1][1] == points[-2][1] and points[-1][0] not in calendar:
        points.pop()
    if len(points) < 2:
        return {**_missing(NO_HISTORY), "session": None}
    (base, before), (session, value) = points[-2:]
    if calendar and session < calendar[-1]:
        return {**_missing(NOT_TRADED), "session": None}
    if (
        any(base < day < session for day in calendar)
        or sessions_between(session, today, calendar=calendar) > MAX_FORWARD_FILL_SESSIONS
    ):
        return {**_missing(GAP), "session": None}
    return {"change": value / before - 1, "since": _iso(base), "session": _iso(session), "reason": None}


def _float(value):
    return float(value) if value is not None else None


def _floats(row):
    return {**row, "changes": {
        period: {**change, "change": _float(change["change"])}
        for period, change in row["changes"].items()
    }}
