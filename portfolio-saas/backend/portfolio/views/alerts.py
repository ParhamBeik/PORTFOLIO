"""Price and filing alerts, and the messages they leave.

Every query starts from `request.user`, so another person's row answers 404 or
is simply not in the list. The rules for when an alert fires are in
`services/alerts.py`."""
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.limits import limit
from marketdata.explore_api import safe_codal_link
from marketdata.jalali import fold_digits
from marketdata.models import CodalAnnouncement, MarketInstrument

from ..models import Alert, Asset
from ..services.alerts import (
    THRESHOLD_KINDS,
    alertable_assets,
    delete_alert,
    followed_companies,
    start_watching,
)
from ..services.catalog import CATALOG_KEY_PREFIXES, ensure_asset
from ..services.valuation import get_latest_prices

MESSAGES_PER_PAGE = 30
MAX_THRESHOLD = Decimal("1e15")
MIN_PERCENT, MAX_PERCENT = Decimal("0.5"), Decimal("50")
#: Thousands separators and the Persian decimal point, as people type them.
_SEPARATORS = str.maketrans({",": "", "٬": "", "،": "", " ": "", "٫": "."})


def _number(raw, message) -> Decimal:
    try:
        value = Decimal(fold_digits(raw).translate(_SEPARATORS))
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite():
        raise ValidationError({"detail": message})
    return value


def _asset_json(asset, prices) -> dict:
    price = prices.get(asset.key)
    return {
        "key": asset.key,
        "name": asset.name,
        "name_fa": asset.name_fa,
        "tse_symbol": asset.tse_symbol,
        "asset_class": asset.asset_class,
        "quote_unit": asset.quote_unit,
        # In `quote_unit`. Null while nothing has priced it yet.
        "price": price if price and price > 0 else None,
    }


def _alert_json(alert, prices) -> dict:
    return {
        "id": alert.id,
        "kind": alert.kind,
        "asset": _asset_json(alert.asset, prices) if alert.asset else None,
        "symbol": alert.symbol,
        "threshold": alert.threshold,
        "threshold_unit": alert.threshold_unit,
        "percent": alert.percent,
        "is_active": alert.is_active,
        # Already past its value: it fires the next time the price crosses.
        "already_past": alert.armed is False,
        "last_fired_at": alert.last_fired_at,
        "created_at": alert.created_at,
    }


def _mine(user):
    return user.alerts.select_related("asset")


class AlertListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        prices = get_latest_prices()
        return Response({"results": [_alert_json(a, prices) for a in _mine(request.user)]})

    def post(self, request):
        user = request.user
        kind = request.data.get("kind")
        if kind not in Alert.Kind.values:
            raise ValidationError({"detail": "Choose what to be told about."})
        cap = limit(user, "alerts")
        if user.alerts.count() >= cap:
            raise ValidationError({"detail": f"You have reached the limit of {cap} alerts. Delete one you no longer need."})
        fields = {"kind": kind}
        if kind == Alert.Kind.FILING:
            fields["symbol"] = self._company(user, request.data.get("symbol"))
        else:
            fields["asset"] = self._asset(user, request.data)
            fields.update(self._condition(kind, request.data))
        if user.alerts.filter(**fields).exists():
            raise ValidationError({"detail": "You already have this alert."})
        alert = Alert(user=user, **fields)
        start_watching(alert)
        try:
            with transaction.atomic():
                alert.save()
        except IntegrityError as exc:
            raise ValidationError({"detail": "You already have this alert."}) from exc
        return Response(_alert_json(alert, get_latest_prices()), status=201)

    @staticmethod
    def _company(user, raw) -> str:
        """A followed company's symbol, or "" for all of them."""
        symbol = str(raw or "").strip()
        if symbol and symbol not in followed_companies([user.id]).get(user.id, {}):
            raise ValidationError({"detail": "Choose a company you hold or watch."})
        return symbol

    @staticmethod
    def _asset(user, data) -> Asset:
        key = str(data.get("asset_key") or "")
        if key:
            asset = alertable_assets().filter(key=key).first()
            if asset is None:
                raise ValidationError({"detail": "This asset has no live price to watch."})
            return asset
        # A watched company nobody holds has no price row yet. Its price is in the
        # market-wide payload already fetched, so adding it costs no request.
        symbol = AlertListCreateView._company(user, data.get("symbol"))
        if not symbol:
            raise ValidationError({"detail": "Choose an asset."})
        return ensure_asset(source=MarketInstrument.Source.TSETMC, symbol=symbol)

    @staticmethod
    def _condition(kind, data) -> dict:
        if kind in THRESHOLD_KINDS:
            message = "Enter a price greater than zero."
            value = _number(data.get("threshold"), message)
            if value != value.quantize(Decimal("0.0001")):
                raise ValidationError({"detail": "At most 4 decimal places."})
            if not 0 < value < MAX_THRESHOLD:
                raise ValidationError({"detail": message})
            unit = data.get("threshold_unit")
            if unit not in Alert.Unit.values:
                raise ValidationError({"detail": "Choose Toman or Rial."})
            return {"threshold": value, "threshold_unit": unit}
        message = "Enter a percent between 0.5 and 50."
        value = _number(data.get("percent"), message)
        if not MIN_PERCENT <= value <= MAX_PERCENT:
            raise ValidationError({"detail": message})
        return {"percent": value.quantize(Decimal("0.01"))}


class AlertDetailView(APIView):
    """Pause, resume or delete one alert."""

    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        alert = get_object_or_404(_mine(request.user), pk=pk)
        active = request.data.get("is_active")
        if not isinstance(active, bool):
            raise ValidationError({"is_active": "Must be true or false."})
        if active and not alert.is_active:
            # What happened while it was paused is not news on resuming.
            start_watching(alert)
            alert.save(update_fields=[
                "is_active", "since", "armed", "moved_up_on", "moved_down_on",
            ])
        elif not active and alert.is_active:
            alert.is_active = False
            alert.save(update_fields=["is_active"])
        return Response(_alert_json(alert, get_latest_prices()))

    def delete(self, request, pk):
        delete_alert(get_object_or_404(request.user.alerts, pk=pk))
        return Response(status=204)


class AlertOptionsView(APIView):
    """What an alert can be set on: priced assets and followed companies."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        prices = get_latest_prices()
        companies = sorted(followed_companies([request.user.id]).get(request.user.id, {}))
        held = set(
            Asset.objects.filter(holdings__account__user=request.user).values_list("id", flat=True)
        )
        # The built-in assets, plus this person's own. What other members added to
        # the shared catalog is left out: it is long, and it is not theirs.
        assets = [
            asset for asset in alertable_assets()
            if asset.id in held or asset.tse_symbol in companies
            or not asset.key.startswith(CATALOG_KEY_PREFIXES)
        ]
        priced = {asset.tse_symbol for asset in assets if asset.tse_symbol}
        addable = MarketInstrument.objects.filter(
            source=MarketInstrument.Source.TSETMC, eligible=True,
            symbol__in=[symbol for symbol in companies if symbol not in priced],
        ).order_by("symbol").values_list("symbol", flat=True)
        return Response({
            "assets": [
                {**_asset_json(asset, prices), "held": asset.id in held} for asset in assets
            ] + [
                {"key": None, "name": symbol, "name_fa": symbol, "tse_symbol": symbol,
                 "asset_class": Asset.AssetClass.STOCK, "quote_unit": "rial",
                 "price": None, "held": False}
                for symbol in addable
            ],
            "companies": companies,
        })


class AlertUnreadView(APIView):
    """The number on the bell. Polled from every page, so it is one indexed count."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"unread": _unread(request.user)})


def _unread(user) -> int:
    return user.alert_events.filter(read_at__isnull=True).count()


class AlertMessageListView(APIView):
    """Messages, newest first. `?before=<id>` continues an earlier page."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        events = request.user.alert_events.select_related("alert__asset")
        before = request.query_params.get("before")
        if before is not None:
            if not (before.isascii() and before.isdigit() and len(before) < 19):
                raise ValidationError({"before": "Must be a message id."})
            events = events.filter(id__lt=int(before))
        page = list(events[:MESSAGES_PER_PAGE + 1])
        shown = page[:MESSAGES_PER_PAGE]
        filings = CodalAnnouncement.objects.in_bulk([e.filing_id for e in shown if e.filing_id])
        return Response({
            "unread": _unread(request.user),
            "more": len(page) > MESSAGES_PER_PAGE,
            "results": [_message_json(event, filings.get(event.filing_id)) for event in shown],
        })


def _message_json(event, filing) -> dict:
    alert = event.alert
    return {
        "id": event.id,
        "kind": alert.kind,
        # No price here beyond the one it fired at: "now" would read as "then".
        "asset": _asset_json(alert.asset, {}) if alert.asset else None,
        "threshold": alert.threshold,
        "threshold_unit": alert.threshold_unit,
        "price": event.price,
        "change_pct": event.change_pct,
        "filing": {
            "symbol": filing.symbol,
            "title": filing.title,
            "link": safe_codal_link(filing.link),
        } if filing else None,
        "created_at": event.created_at,
        "read": event.read_at is not None,
    }


class AlertMessageReadView(APIView):
    """Mark `{"ids": [...]}` read, or everything up to `{"up_to": id}`.

    `up_to` is the newest message on the reader's screen: one that arrived since
    has not been seen and stays unread.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        ids, up_to = request.data.get("ids"), request.data.get("up_to")
        unread = request.user.alert_events.filter(read_at__isnull=True)
        if type(up_to) is int:
            unread = unread.filter(id__lte=up_to)
        elif isinstance(ids, list) and len(ids) <= 200 and all(type(i) is int for i in ids):
            unread = unread.filter(id__in=ids)
        else:
            raise ValidationError({"ids": "Send a list of message ids, or up_to."})
        unread.update(read_at=timezone.now())
        return Response({"unread": _unread(request.user)})
