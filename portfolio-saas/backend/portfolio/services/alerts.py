"""Price and filing alerts: when one fires, and when it must stay quiet.

Everything here reads what the app already stored: the price map every screen
uses, the live `Price` rows, and Codal filings. No provider is asked for anything.

Units. Asset prices are in `Asset.quote_unit` (Rial for a listed share, Toman for
the rest). A threshold is stored as typed, with its unit, and `level` is the one
place it is converted.

Firing once. Each alert carries its own state (`armed`, `moved_*_on`) and `_fire`
changes that state and writes the message in one transaction, only if the state
is still what the check read. Two checks running together produce one message.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from marketdata import calendars, jalali
from marketdata.currency import convert_quote
from marketdata.models import CodalAnnouncement

from ..models import (
    USD_QUOTED_KEYS,
    Alert,
    AlertEvent,
    Asset,
    Holding,
    Price,
    WatchlistItem,
    newest_prices,
    positive_price_q,
)
from .alert_delivery import deliver
from .valuation import (
    _ARCHIVE_DROP_FLOOR,
    _ARCHIVE_SPIKE_CEILING,
    MAX_FORWARD_FILL_SESSIONS,
    get_latest_prices,
)

#: How far back past its value a price must go before the same alert can fire
#: again. Without it, a price hovering at the value sends a message a minute.
REARM_BAND = Decimal("0.005")

#: Filings are found this long after publication at the latest. Discovery can lag
#: a day or two; anything older arriving now is history being filled in.
FILING_WINDOW_DAYS = 7

#: An official close filed this long after midnight or sooner is an earlier
#: session's: the exchange opens at 09:00 Tehran.
BEFORE_OPENING = timedelta(hours=8, minutes=30)

EVENT_RETENTION_DAYS = 90
EVENT_CAP_PER_USER = 500

THRESHOLD_KINDS = (Alert.Kind.PRICE_ABOVE, Alert.Kind.PRICE_BELOW)


def alertable_assets():
    """Shared assets with a feed. Property and hand-priced bars have none, and a
    hand-typed price is one member's edit that must not set off another's alert."""
    return Asset.objects.filter(
        is_active=True, is_house=False, is_manual=False, owner__isnull=True
    )


# ---------------------------------------------------------------- thresholds


def level(alert) -> Decimal:
    """The alert's value in the unit its asset is quoted in."""
    return convert_quote(
        alert.threshold, from_unit=alert.threshold_unit, to_unit=alert.asset.quote_unit
    )


def _reached(alert, price) -> bool:
    return price >= level(alert) if alert.kind == Alert.Kind.PRICE_ABOVE else price <= level(alert)


def next_armed(alert, price):
    """`(armed, fires)` after seeing `price`."""
    if _reached(alert, price):
        return False, alert.armed is True
    if alert.armed is None:
        return True, False
    if alert.kind == Alert.Kind.PRICE_ABOVE:
        came_back = price <= level(alert) * (1 - REARM_BAND)
    else:
        came_back = price >= level(alert) * (1 + REARM_BAND)
    return alert.armed or came_back, False


def check_prices() -> int:
    alerts = list(
        Alert.objects.filter(is_active=True, kind__in=THRESHOLD_KINDS, asset__in=alertable_assets())
        .select_related("asset")
    )
    if not alerts:
        return 0
    prices = get_latest_prices()
    events = []
    for alert in alerts:
        price = prices.get(alert.asset.key)
        if not price or price <= 0:
            continue
        armed, fires = next_armed(alert, price)
        if armed == alert.armed:
            continue
        unchanged = _unchanged(alert).filter(armed=alert.armed)
        if fires:
            events += _fire(unchanged, alert, {"armed": armed}, price=price)
        else:
            unchanged.update(armed=armed)
    deliver(events)
    return len(events)


def _unchanged(alert):
    """The alert, if nobody paused, resumed or deleted it since it was read."""
    return Alert.objects.filter(pk=alert.pk, is_active=True, since=alert.since)


def _fire(unchanged, alert, state, **fields) -> list:
    """Move the alert to `state` and write its message, or do neither."""
    with transaction.atomic():
        if not unchanged.update(last_fired_at=timezone.now(), **state):
            return []
        return [AlertEvent.objects.create(user_id=alert.user_id, alert=alert, **fields)]


# --------------------------------------------------------------- daily moves


def daily_moves(asset_ids, now=None) -> dict:
    """`{asset_id: (percent, price)}` against the last price before today, Tehran.

    ARCHIVE rows are an official close, often filed after midnight. Such a row is
    never a trade of today; filed before the market opens it closed an earlier
    session, which makes it the best baseline there is.
    """
    today = jalali.tehran_day(now)
    midnight = jalali.tehran_midnight(today)
    usable = positive_price_q() & (
        ~Q(asset__key__in=USD_QUOTED_KEYS)
        | Q(price_unit=Price.Unit.IRT, price_unit_verified=True)
    )
    earlier = Q(fetched_at__lt=midnight) | Q(
        source="ARCHIVE", fetched_at__lt=midnight + BEFORE_OPENING
    )
    before = {
        row.asset_id: row
        for row in newest_prices(usable & earlier, asset_ids).select_related("asset")
    }
    traded = newest_prices(
        usable & Q(fetched_at__gte=midnight) & ~Q(source="ARCHIVE"), asset_ids
    )
    moves = {}
    for row in traded:
        base = before.get(row.asset_id)
        if base is None or _too_old(base, today):
            continue
        ratio = row.price / base.price
        # The band every price screen uses: past it, one of the two is broken.
        if _ARCHIVE_DROP_FLOOR <= ratio <= _ARCHIVE_SPIKE_CEILING:
            moves[row.asset_id] = ((ratio - 1) * 100, row.price)
    return moves


def _too_old(row, today) -> bool:
    """Whether `row` is past the forward-fill bound: an outage, not yesterday."""
    day = jalali.tehran_day(row.fetched_at)
    if (today - day).days <= MAX_FORWARD_FILL_SESSIONS:
        return False  # fewer days than sessions allowed; skip the calendar query
    return calendars.sessions_between(
        jalali.from_gregorian(day), jalali.from_gregorian(today),
        market=calendars.market_for_asset(row.asset),
    ) > MAX_FORWARD_FILL_SESSIONS


def _moved_field(alert, change):
    """Which "already told today" field this change belongs to, or None if too small."""
    if change >= alert.percent:
        return "moved_up_on"
    if change <= -alert.percent:
        return "moved_down_on"
    return None


def check_daily_moves(now=None) -> int:
    alerts = list(
        Alert.objects.filter(
            is_active=True, kind=Alert.Kind.DAILY_MOVE, asset__in=alertable_assets()
        )
    )
    if not alerts:
        return 0
    moves = daily_moves({alert.asset_id for alert in alerts}, now)
    today = jalali.tehran_day(now)
    events = []
    for alert in alerts:
        change, price = moves.get(alert.asset_id, (Decimal("0"), None))
        field = _moved_field(alert, change)
        if field is None or getattr(alert, field) == today:
            continue
        unchanged = _unchanged(alert).filter(**{field: getattr(alert, field)})
        events += _fire(
            unchanged, alert, {field: today},
            price=price, change_pct=change.quantize(Decimal("0.01")),
        )
    deliver(events)
    return len(events)


# ------------------------------------------------------------------- filings


def followed_companies(user_ids) -> dict:
    """`{user_id: {symbol: followed since}}`: what each person holds or watches."""
    found = defaultdict(dict)
    held = Holding.objects.filter(
        account__user_id__in=user_ids, quantity_atomic__gt=0
    ).exclude(asset__tse_symbol="").values_list(
        "account__user_id", "asset__tse_symbol", "created_at"
    )
    watched = WatchlistItem.objects.filter(user_id__in=user_ids).values_list(
        "user_id", "symbol", "created_at"
    )
    for user_id, symbol, since in [*held, *watched]:
        known = found[user_id].get(symbol)
        found[user_id][symbol] = min(known, since) if known else since
    return found


def _published_at(filing):
    # A filing with no time of day is dated to the end of its day: read as
    # midnight, it would look older than an alert set that morning.
    return jalali.to_datetime(filing["date_publish"], filing["time_publish"] or "23:59:59")


def recent_filings(symbols, now=None, fields=()) -> dict:
    """`{symbol: [filing]}` published in the last FILING_WINDOW_DAYS, oldest id first."""
    oldest = jalali.from_gregorian(jalali.tehran_day(now) - timedelta(days=FILING_WINDOW_DAYS))
    by_symbol = defaultdict(list)
    for filing in CodalAnnouncement.objects.filter(
        symbol__in=symbols, date_publish__gte=oldest
    ).order_by("id").values("id", "symbol", "date_publish", "time_publish", *fields):
        filing["published"] = _published_at(filing)
        if filing["published"] is not None:
            by_symbol[filing["symbol"]].append(filing)
    return by_symbol


def check_filings(now=None) -> int:
    """Tell people about filings published after they asked."""
    alerts = list(Alert.objects.filter(is_active=True, kind=Alert.Kind.FILING).order_by("id"))
    if not alerts:
        return 0
    follows = followed_companies({alert.user_id for alert in alerts if not alert.symbol})
    wanted = {alert.symbol for alert in alerts if alert.symbol}
    wanted.update(symbol for symbols in follows.values() for symbol in symbols)
    by_symbol = recent_filings(wanted, now)
    told = set(
        AlertEvent.objects.filter(
            user_id__in={alert.user_id for alert in alerts},
            filing_id__in=[f["id"] for filings in by_symbol.values() for f in filings],
        ).values_list("user_id", "filing_id")
    )

    events = []
    for alert in alerts:
        # Following a company does not make its older filings news.
        since = {alert.symbol: alert.since} if alert.symbol else {
            symbol: max(alert.since, followed)
            for symbol, followed in follows.get(alert.user_id, {}).items()
        }
        for symbol, start in since.items():
            for filing in by_symbol.get(symbol, ()):
                if filing["published"] < start or (alert.user_id, filing["id"]) in told:
                    continue
                told.add((alert.user_id, filing["id"]))
                events += _tell_filing(alert, filing["id"])
    deliver(events)
    return len(events)


def _tell_filing(alert, filing_id) -> list:
    with transaction.atomic():
        if not _unchanged(alert).update(last_fired_at=timezone.now()):
            return []
        event, created = AlertEvent.objects.get_or_create(
            user_id=alert.user_id, filing_id=filing_id, defaults={"alert": alert}
        )
        return [event] if created else []


# ----------------------------------------------------------------- lifecycle


def start_watching(alert) -> None:
    """Set the starting state, when an alert is made and when it is resumed.

    A condition that is already true is not news, so it is recorded as seen: the
    person hears about the next time it happens. Does not save.
    """
    alert.is_active = True
    alert.since = timezone.now()
    alert.armed = alert.moved_up_on = alert.moved_down_on = None
    if alert.kind in THRESHOLD_KINDS:
        price = get_latest_prices().get(alert.asset.key)
        if price and price > 0:
            alert.armed, _fires = next_armed(alert, price)
    elif alert.kind == Alert.Kind.DAILY_MOVE:
        change, _price = daily_moves([alert.asset_id]).get(alert.asset_id, (Decimal("0"), None))
        field = _moved_field(alert, change)
        if field:
            setattr(alert, field, jalali.tehran_day())


def delete_alert(alert) -> None:
    """Delete an alert and its messages.

    A filing another of the person's alerts also covers moves to that one: its
    message is the only record that they were told, and without it that alert
    would announce the same filing again a minute later.
    """
    with transaction.atomic():
        if alert.kind == Alert.Kind.FILING:
            for other in alert.user.alerts.filter(kind=Alert.Kind.FILING).exclude(pk=alert.pk):
                shared = alert.events.all()
                if other.symbol:
                    shared = shared.filter(filing_id__in=CodalAnnouncement.objects.filter(
                        symbol=other.symbol, id__in=list(shared.values_list("filing_id", flat=True)),
                    ).values_list("id", flat=True))
                shared.update(alert=other)
        alert.delete()


def prune_events(now=None) -> int:
    """Keep messages for 90 days and at most 500 per person.

    The cap spares anything a filing check could still see: deleting that row
    would let the same filing be announced a second time.
    """
    now = now or timezone.now()
    deleted, _ = AlertEvent.objects.filter(
        created_at__lt=now - timedelta(days=EVENT_RETENTION_DAYS)
    ).delete()
    settled = now - timedelta(days=FILING_WINDOW_DAYS + 1)
    crowded = AlertEvent.objects.order_by().values("user_id").annotate(n=Count("id")).filter(
        n__gt=EVENT_CAP_PER_USER
    )
    for row in crowded:
        mine = AlertEvent.objects.filter(user_id=row["user_id"])
        oldest_kept = mine.order_by("-id").values_list("id", flat=True)[EVENT_CAP_PER_USER - 1]
        deleted += mine.filter(id__lt=oldest_kept, created_at__lt=settled).delete()[0]
    return deleted
