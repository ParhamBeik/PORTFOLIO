"""What the portfolio is worth -- now, on a date, and over time.

Live valuation, the net-worth series, the price screen and performance.
All of it reads; none of it writes."""
import bisect
import hashlib
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, Max, Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from ..models import Account, Holding, LedgerEntry, Liability, Price, Snapshot, Transaction
from ..services import get_latest_prices, value_account, value_user
from ..services.catalog import resolve_asset_key
from ..services.changes import holding_changes
from ..services.valuation import (
    FX_CARRY_DAYS,
    HIDDEN_ADJUSTMENT_MAX_DAYS,
    SYNTHETIC_HISTORY_MAX_DAYS,
    compute_dynamic_net_worth_series,
)
from ..services.visibility import hidden_asset_ids
from ..services.deflator import CpiUnavailable, cpi_for_date, cpi_unavailable_body, normalize_basis
from ..services.performance import account_performance
from ..services.price_history import correction_shifts, price_history
from ._common import _express_real_toman, _express_usd_real, _fx_rate, _int_param, _scope, _with_usd
from marketdata import jalali
from marketdata.codal_discovery import promoting
from marketdata.currency import is_tse_priced
from marketdata.integrity import MAX_FORWARD_FILL_SESSIONS, MIN_COVERAGE, compute_symbol_integrity
from marketdata.jalali import from_gregorian, tehran_day, tehran_midnight
from marketdata.models import (
    GoldCurrencyHistory,
    SymbolIntegrity,
)
from marketdata.provenance import (
    toman_per_dollar, toman_per_tether,
)


def _dated_fx_rates(days, symbol):
    """{gregorian day: Toman per unit or None} at each day's OWN accepted close.

    A past close divided by today's dollar rate is a different number from what
    the portfolio was worth in dollars that day -- the snapshot chart did exactly
    that for every point. One warehouse read covers the whole window.
    """
    if not days:
        return {}
    loader = toman_per_tether if symbol == "USDT_IRT" else toman_per_dollar
    rates, sorted_dates = loader([from_gregorian(day) for day in days])
    result = {}
    for day in days:
        index = bisect.bisect_right(sorted_dates, from_gregorian(day)) - 1
        source = sorted_dates[index] if index >= 0 else None
        seen = jalali.to_gregorian(source) if source else None
        rate = rates.get(source) if seen and (day - seen).days <= FX_CARRY_DAYS else None
        result[day] = Decimal(rate) if rate else None
    return result


class AccountPerformanceView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, account_id):
        account = request.user.accounts.filter(pk=account_id).first()
        if account is None:
            return Response({"detail": "Account not found."}, status=404)
        try:
            payload = account_performance(
                account, basis=request.query_params.get("basis")
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response(payload)


class AccountDataQualityView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, account_id):

        account = request.user.accounts.filter(pk=account_id).first()
        if account is None:
            raise NotFound("Account not found.")
        from marketdata.coverage_report import classify_archive_state
        from marketdata.models import ArchiveFetchState

        holdings = list(account.holdings.filter(is_hidden=False).select_related("asset"))
        # The backfill job behind each holding's history, so a gap is shown with
        # what is being done about it rather than as a bare failure.
        states = {
            (row.symbol, row.endpoint): row
            for row in ArchiveFetchState.objects.filter(
                symbol__in={h.asset.tse_symbol or h.asset.brs_symbol for h in holdings} - {""}
            )
        }
        assets = []
        for holding in holdings:
            asset = holding.asset
            symbol = asset.tse_symbol or asset.brs_symbol
            if asset.is_house or asset.is_manual or not symbol:
                assets.append({
                    "asset_key": asset.key,
                    # Named as Home names it; the provider code (IR_COIN_EMAMI) is not.
                    "label": holding.label,
                    "symbol": symbol or None,
                    "passes_gate": None,
                    "quality_status": "manual",
                    "reason_codes": ["manual_valuation"],
                })
                continue
            try:
                result = compute_symbol_integrity(
                    symbol,
                    start=request.query_params.get("from"),
                    end=request.query_params.get("to"),
                )
            except (TypeError, ValueError) as exc:
                return Response({"detail": str(exc)}, status=400)
            endpoint = (
                ArchiveFetchState.Endpoint.STOCK_CANDLE_ADJUSTED if asset.tse_symbol
                else ArchiveFetchState.Endpoint.CRYPTO_DAILY if asset.asset_class == "Crypto"
                else ArchiveFetchState.Endpoint.GOLD_DAILY
            )
            state = states.get((symbol, endpoint))
            assets.append({
                "asset_key": asset.key,
                **result,
                "label": holding.label,
                "repair_state": classify_archive_state(state) if state else "not_scheduled",
                "next_repair_at": state.next_attempt_at.isoformat() if state and state.next_attempt_at else None,
                "last_repaired_at": state.last_success_at.isoformat() if state and state.last_success_at else None,
            })

        assessed = [item for item in assets if item["passes_gate"] is not None]
        payload = {
            "account_id": account.id,
            "assets": assets,
            "passing_assets": sum(bool(item["passes_gate"]) for item in assessed),
            "assessed_assets": len(assessed),
            "quality_status": (
                "complete" if assessed and all(item["passes_gate"] for item in assessed)
                else "partial" if assessed
                else "unavailable"
            ),
            "known_limits": [
                {
                    "code": "no_iranian_holiday_calendar",
                    "detail": "Clock-based market state can poll on unobserved holidays until provider state refreshes.",
                },
                *([] if promoting() else [{
                    "code": "codal_page_cap",
                    "detail": "Codal verification is complete only to the configured five-page archive cap.",
                }]),
                {
                    "code": "market_state_cache_ttl",
                    "detail": "Provider market state is cached for 3600 seconds and has no external fallback.",
                },
            ],
        }
        # Warehouse coverage is operator telemetry (row counts across the
        # whole store). A member asking "can I trust MY symbols" does not
        # need it, and computing it is the expensive half of this view.
        if request.user.role == "admin":
            from marketdata.coverage_report import build_warehouse_coverage
            payload["warehouse_coverage"] = build_warehouse_coverage()
        return Response(payload)


class ValuationView(APIView):
    """Current valuation, optionally scoped to one portfolio via `?account=`.

    No `?account=` (or "All portfolios") aggregates every account the user owns.
    """

    def get(self, request):
        as_of = request.query_params.get("as_of")
        basis = request.query_params.get("basis") or "nominal_toman"
        account = _scope(request)

        # Historical as-of (any basis) must use the warehouse path.
        # Live requests keep the live price path; usd_real is applied after.
        if as_of:
            from portfolio.services.valuation import value_as_of
            res = value_as_of(request.user, account=account, as_of=as_of, basis=basis)
            return Response(res)

        if account is not None:
            valuation = value_account(account)
            # value_account omits the price map; attach it so _with_usd can
            # convert to USD like the aggregate path does.
            valuation["prices"] = get_latest_prices()
        else:
            valuation = value_user(request.user)
        valuation = _with_usd(valuation)
        if basis in {"usd_real", "usd_denominated", "usdt_denominated"}:
            valuation = _express_usd_real(valuation, basis)
        elif basis == "real_toman":
            valuation = _express_real_toman(valuation)
        else:
            # Stamped on every path, not just the converted ones. The client keeps
            # the previous payload on screen while the next one loads, so a basis
            # switch briefly rendered Toman figures under a dollar sign -- reading
            # the basis off the DATA rather than off the picker keeps the number
            # and its currency describing the same thing.
            valuation["basis"] = "nominal_toman"
        return Response(valuation)


class HoldingChangesView(APIView):
    """How much each holding moved, what that did to the total, and what stands beside it.

    One answer for every holding and all four periods, optionally scoped to one
    portfolio via `?account=`. Always Toman: see `services/changes.py`.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(holding_changes(request.user, _scope(request), explain=True))


class AccountValuationView(APIView):
    """Current valuation for one account."""

    def get(self, request, account_id):
        account = request.user.accounts.filter(pk=account_id).first()
        if account is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        as_of = request.query_params.get("as_of")
        basis = request.query_params.get("basis") or "nominal_toman"
        if as_of:
            from portfolio.services.valuation import value_as_of
            res = value_as_of(request.user, account=account, as_of=as_of, basis=basis)
            return Response({
                "id": account.id,
                "name": account.name,
                **res
            })

        result = value_account(account)
        result["prices"] = get_latest_prices()
        result = _with_usd(result)
        if basis in {"usd_real", "usd_denominated", "usdt_denominated"}:
            result = _express_usd_real(result, basis)
        elif basis == "real_toman":
            result = _express_real_toman(result)
        else:
            result["basis"] = "nominal_toman"
        return Response({
            "id": account.id,
            "name": account.name,
            **result,
        })


def _subtract_hidden_holdings(user, account, series, now) -> None:
    """Net switched-off holdings out of a recorded net-worth series, in place.

    Stored snapshots are a faithful record of everything owned; the tick that
    hides an asset is a view preference applied at read time. Subtracting here --
    over the whole window rather than from the moment the box was unticked --
    is what keeps the line continuous instead of putting a cliff in it on the day
    the user changed their mind.

    The subtrahend comes from the same routine that draws the synthetic series,
    so both sides of the arithmetic resolve a past price identically. Days where
    a hidden asset had no real close and its live price stood in are marked
    `approximated` rather than silently adjusted, and the result is floored at
    zero: a stale snapshot paired with a since-appreciated property could
    otherwise subtract past the total and draw a negative net worth.

    Recomputation is bounded at HIDDEN_ADJUSTMENT_MAX_DAYS. Points older than
    that reuse the oldest adjustment that WAS computed rather than going
    unadjusted: leaving them alone would put the hidden asset back into the far
    end of the line and draw exactly the cliff this function exists to avoid,
    only at the bound instead of at the day the box was unticked. Carrying the
    value back is an estimate, and says so.
    """
    if not series:
        return
    accounts = [account] if account is not None else list(user.accounts.all())
    if not hidden_asset_ids(accounts):
        return
    earliest = min(row["date"] for row in series)
    span = (tehran_day(now) - datetime.strptime(earliest, "%Y-%m-%d").date()).days + 1
    span = max(1, min(span, HIDDEN_ADJUSTMENT_MAX_DAYS))
    hidden = compute_dynamic_net_worth_series(
        user, account=account, days=span, only_hidden=True, max_days=span
    )
    if not hidden:
        return
    # Both sides key on the Tehran calendar day ("%Y-%m-%d"): the snapshot rows
    # via Snapshot.day (set from tehran_day) and the subtrahend via tehran_day(now).
    by_date = {row["date"]: row for row in hidden}
    oldest = min(by_date)
    for row in series:
        adjustment = by_date.get(row["date"])
        beyond_reach = adjustment is None
        if beyond_reach:
            adjustment = by_date[oldest]
        snap_total = Decimal(row["total"])
        hidden_total = Decimal(adjustment["total"])
        # A photograph taken before those holdings existed cannot contain them.
        # Subtracting anyway floors every such day at zero -- the Aug 2026 hole.
        if snap_total < hidden_total:
            continue
        net = snap_total - hidden_total
        row["total"] = str(max(net, Decimal("0")))
        row["approximated"] = beyond_reach or bool(adjustment["approximated"])


def _cpi_window_provenance(series: list[dict]) -> dict:
    """The inflation this chart actually divided by, and where it came from.

    "After inflation" is a claim about a rate, and until now the rate itself
    never appeared: the reader saw two diverging lines and had to take the size
    of the gap on faith. A projection running at triple the published pace looks
    exactly like a projection running at the right one.

    `applied_annual_rate` is the pace implied by the CPI at the two ends of the
    drawn window, annualized -- not the configured knob, which is only one of
    the inputs (a window spanning Nowruz interpolates between two anchors, one
    of which may be a published figure). That is the number the line is made of,
    so that is the number to show.
    """
    provenance = {
        "source": settings.CPI_SOURCE,
        "base_jalali_year": min(settings.CPI_BY_JALALI_YEAR),
        "verified_through_jalali_year": settings.CPI_VERIFIED_THROUGH_YEAR,
        "estimated_jalali_years": sorted(settings.CPI_ESTIMATED_YEARS),
        "applied_annual_rate": None,
    }
    if len(series) < 2:
        return provenance
    first = datetime.strptime(series[0]["date"], "%Y-%m-%d").date()
    last = datetime.strptime(series[-1]["date"], "%Y-%m-%d").date()
    span_days = (last - first).days
    if span_days <= 0:
        return provenance
    start_cpi = cpi_for_date(first)
    end_cpi = cpi_for_date(last)
    if start_cpi > 0 and end_cpi > 0:
        provenance["applied_annual_rate"] = (end_cpi / start_cpi) ** (365.0 / span_days) - 1.0
    return provenance


def _net_flows_after(accounts, series, basis):
    """Money the owner moved in (+) or out (-) after the window's first point.

    The chart's headline change is last minus first, so without this a deposit
    read as a gain: adding 1B Toman of cash printed "+70%" in green. Opening
    cash counts too -- it is money brought in, and the rebuilt history before
    it does not hold it. So does a trade in a portfolio that does not track
    cash: its money comes from and goes back outside. `None` when a flow cannot be expressed in the basis.
    """
    if not series or not accounts:
        return "0"
    from ..services.ledger import external_flows
    from ..services.performance import _flow_amount

    # The first point is that day's close, so a flow on the same day is inside it.
    first_day = datetime.strptime(series[0]["date"], "%Y-%m-%d").date()
    start = tehran_midnight(first_day + timedelta(days=1))
    net = Decimal("0")
    for entry, sign in external_flows(accounts):
        if entry.timestamp < start:
            continue
        amount = _flow_amount(entry, basis)
        if amount is None:
            return None
        net += sign * amount
    return str(net.quantize(Decimal("0.01")))


SNAPSHOT_CACHE_TTL = 60


def _snapshots_cache_key(user, account, today, raw_days, basis, include_real) -> str:
    """Self-invalidating key for SnapshotListView so repeat loads hit Redis."""
    acct_qs = Account.objects.filter(pk=account.pk) if account is not None else user.accounts.all()
    hold_qs = Holding.objects.filter(account=account) if account is not None else Holding.objects.filter(account__user=user)
    liab_qs = Liability.objects.filter(account=account) if account is not None else Liability.objects.filter(account__user=user)
    led_qs = LedgerEntry.objects.filter(account=account) if account is not None else LedgerEntry.objects.filter(account__user=user)
    snap_qs = Snapshot.objects.filter(user=user, account=account) if account is not None else Snapshot.objects.filter(user=user, account=None)

    acct_sig = acct_qs.aggregate(c=Count("id"), u=Max("updated_at"), cash=Sum("cash_balance_tomans"))
    hold_sig = hold_qs.aggregate(
        c=Count("id"),
        u=Max("updated_at"),
        q=Sum("quantity_atomic"),
        h=Count("id", filter=Q(is_hidden=True)),
    )
    liab_sig = liab_qs.aggregate(c=Count("id"), u=Max("updated_at"), s=Sum("amount_tomans"))
    led_sig = led_qs.aggregate(c=Count("id"), u=Max("updated_at"), r=Count("id", filter=Q(removed_at__isnull=False)))
    snap_sig = snap_qs.aggregate(c=Count("id"), m=Max("id"), s=Sum("total_value_tomans"))
    price_max = Price.objects.order_by("-id").values_list("id", flat=True).first() or 0
    fx_max = GoldCurrencyHistory.objects.order_by("-id").values_list("id", flat=True).first() or 0
    cpi_sig = (
        tuple(sorted((getattr(settings, "CPI_BY_JALALI_YEAR", None) or {}).items())),
        tuple(sorted(getattr(settings, "CPI_ESTIMATED_YEARS", None) or ())),
        getattr(settings, "CPI_VERIFIED_THROUGH_YEAR", None),
    )
    raw = repr((
        user.id,
        account.id if account is not None else "all",
        today.isoformat(),
        raw_days,
        basis,
        include_real,
        acct_sig,
        hold_sig,
        liab_sig,
        led_sig,
        snap_sig,
        price_max,
        fx_max,
        cpi_sig,
    ))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"snapshots:v1:{user.id}:{account.id if account is not None else 'all'}:{digest}"


class SnapshotListView(APIView):
    """Completed Tehran-day closes plus today's derived point and trade markers."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        raw_days = request.query_params.get("days", "30")
        show_all = raw_days == "all"
        if show_all:
            days = None
        else:
            try:
                days = int(raw_days)
            except (TypeError, ValueError):
                days = 30
            days = max(1, min(days, 3650))
        now = timezone.now()
        today = tehran_day(now)
        account = _scope(request)
        basis = request.query_params.get("basis") or "nominal_toman"
        include_real = request.query_params.get("include_real") == "1"
        cache_key = _snapshots_cache_key(request.user, account, today, raw_days, basis, include_real)
        cached_payload = cache.get(cache_key)
        if cached_payload is not None:
            resp = Response(cached_payload)
            resp["X-Cache"] = "HIT"
            return resp
        snapshots = Snapshot.objects.filter(user=request.user, day__lt=today)
        if not show_all:
            snapshots = snapshots.filter(day__gte=today - timedelta(days=days - 1))
        if account is not None:
            snapshots = snapshots.filter(account=account)
        else:
            snapshots = snapshots.filter(account=None)
        prices = get_latest_prices()
        usd_rate = Decimal(prices.get("usd_cash", 0) or 0)

        daily = list(snapshots.values(
            "day", "total_value_tomans", "is_estimated", "is_session_close"
        ).order_by("day"))

        accounts = [account] if account is not None else list(request.user.accounts.all())
        holdings_only = bool(accounts) and not LedgerEntry.objects.filter(
            account__in=accounts,
            kind__in=[LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL],
        ).exists()
        has_holdings = Holding.objects.filter(account__in=accounts).exists() if accounts else False

        short_window = not show_all and days <= SYNTHETIC_HISTORY_MAX_DAYS
        # Only synthesise when there is genuinely nothing recorded to draw.
        # This used to compare the number of observed days against the number of
        # CALENDAR days in the window; markets are shut on Thursday and Friday,
        # so that comparison was permanently true for every holdings-only
        # account and threw away real snapshots on every single request in
        # favour of a recomputed estimate. Recorded history always wins.
        use_synthetic = has_holdings and holdings_only and len(daily) < 2

        if use_synthetic:
            synth_days = days if short_window else SYNTHETIC_HISTORY_MAX_DAYS
            dynamic = compute_dynamic_net_worth_series(
                request.user, account=account, days=synth_days
            )
            series = [
                {
                    "timestamp": row["date"],
                    "date": row["date"],
                    "total": row["total"],
                    "total_usd": row["total_usd"],
                    "is_estimated": True,
                    "is_session_close": False,
                }
                for row in dynamic
            ]
        else:
            current_total = (
                value_account(account, include_hidden=True)["total"]
                if account else value_user(request.user, include_hidden=True)["total"]
            )
            daily.append({
                "day": today, "total_value_tomans": current_total,
                "is_estimated": False, "is_session_close": False,
            })

            # A corrected opening was wrong on every recorded day, not only today.
            shifts = correction_shifts(request.user, account)
            series = []
            for row in daily:
                total = Decimal(row["total_value_tomans"] or 0)
                if row["day"] < today:
                    total += shifts.get(row["day"].isoformat(), 0)
                day_str = row["day"].strftime("%Y-%m-%d")
                series.append({
                    "timestamp": day_str,
                    "date": day_str,
                    "total": str(total),
                    "total_usd": None,
                    "is_estimated": bool(row["is_estimated"]),
                    "is_session_close": bool(row["is_session_close"]),
                })
            # Snapshots record everything owned, so anything switched off has to
            # come back out here -- across the whole window, not from today
            # forward, or the chart would step down on the day the box was
            # unticked. USD is derived after the subtraction for the same reason.
            _subtract_hidden_holdings(request.user, account, series, now)

        # Today divides by the live quote; every earlier day by its own close.
        chart_days = [datetime.strptime(row["date"], "%Y-%m-%d").date() for row in series]
        past_days = sorted({day for day in chart_days if day < today})
        usd_by_day = _dated_fx_rates(past_days, "USD")
        for row, day in zip(series, chart_days):
            total = Decimal(str(row["total"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            row["total"] = str(total)
            rate = usd_rate if day >= today else usd_by_day.get(day)
            row["total_usd"] = str(round(total / rate, 2)) if rate and rate > 0 else None

        trades = (
            Transaction.objects.filter(
                account__user=request.user,
                asset__isnull=False,
                kind__in=[LedgerEntry.Kind.BUY, LedgerEntry.Kind.SELL],
            )
            .select_related("asset")
            .order_by("timestamp")
        )
        if not show_all:
            trades = trades.filter(timestamp__gte=now - timedelta(days=days))
        if account is not None:
            trades = trades.filter(account=account)
        markers = [
            {
                "timestamp": t.timestamp.isoformat(),
                "side": t.side,
                "asset_key": t.asset.key,
                "asset_name": t.asset.name,
                "quantity": str(t.quantity),
                "price_tomans": str(t.price_tomans),
                "unit_price_currency": "rial" if is_tse_priced(t.asset) else "toman",
            }
            for t in trades
        ]
        # A denominated basis divides every point by one live rate; `real_toman`
        # divides each point by the CPI *of its own day*, which is the whole
        # point of a real series -- hence a per-row divisor rather than one.
        if basis in ("usd_denominated", "usdt_denominated"):
            fx_rate, source = _fx_rate(prices, normalize_basis(basis))
            dated = usd_by_day if source == "USD" else _dated_fx_rates(past_days, "USDT_IRT")
            # A past day with no accepted rate has no dollar value: it becomes a
            # gap in the chart rather than a Toman figure divided by today's rate.
            divisor = (lambda row: (  # noqa: E731
                fx_rate if row["date"] >= today.isoformat()
                else dated.get(datetime.strptime(row["date"], "%Y-%m-%d").date())
            )) if fx_rate > 0 else None
        elif basis == "real_toman":
            divisor = _real_divisor
        else:
            divisor = None
        # Computed before the nominal series is divided in place below, and
        # through the same `_divide_series`, so the embedded real series is the
        # one `basis=real_toman` would have returned for the same request.
        real = None
        if (
            request.query_params.get("include_real") == "1"
            and normalize_basis(basis) == "nominal_toman"
        ):
            real = _real_payload(series)
        if divisor:
            _divide_series(series, divisor)
            if basis in ("usd_denominated", "usdt_denominated"):
                # `total` is now the dollar figure, so `total_usd` is the same
                # number. Left alone it was divided by the rate a second time:
                # a 4,338 USD book reported total_usd = 0.0159.
                for row in series:
                    row["total_usd"] = row["total"]
        # The basis these points are actually IN, which is not always the one that
        # was asked for: with no FX rate available `divisor` is None and the series
        # stays in Toman, and the chart would have gone on labelling it dollars.
        # It also closes the same race the valuation payload carries this field
        # for -- the client keeps the previous series on screen while the next one
        # loads, so a basis switch drew Toman under a dollar axis until it landed.
        applied_basis = basis if divisor else "nominal_toman"
        payload = {
            "series": series,
            "trades": markers,
            "basis": applied_basis,
            "net_flows": _net_flows_after(accounts, series, applied_basis),
        }
        if applied_basis == "real_toman":
            payload["cpi"] = _cpi_window_provenance(series)
        if real is not None:
            # The "vs inflation" view draws this next to the nominal line. It
            # used to be a second full request -- a fresh live valuation and
            # the hidden-holdings replay again -- for a per-day CPI division.
            payload["real"] = real
        cache.set(cache_key, payload, SNAPSHOT_CACHE_TTL)
        return Response(payload)


def _real_divisor(row):
    return Decimal(str(cpi_for_date(row.get("date") or row.get("timestamp")))) / Decimal("100")


def _divide_series(series, divisor):
    for row in series:
        rate = divisor(row)
        if row.get("total") is not None:
            row["total"] = float(Decimal(str(row["total"])) / rate) if rate else None


def _real_payload(series):
    """The `basis=real_toman` body for a nominal series, or its CPI error body."""
    real_series = [dict(row) for row in series]
    try:
        _divide_series(real_series, _real_divisor)
        provenance = _cpi_window_provenance(real_series)
    except CpiUnavailable as exc:
        # Same refusal the real_toman request gets from config/api.py: never a
        # nominal number wearing a "real" label.
        return cpi_unavailable_body(exc)
    return {"series": real_series, "basis": "real_toman", "cpi": provenance}


class LatestPricesView(APIView):
    """The shared global price map everyone reads. Cached and global."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        prices = get_latest_prices()
        return Response({k: float(v) for k, v in prices.items()})


#: Widest window the price-history screen may ask for, in days.
PRICE_HISTORY_MAX_DAYS = 1825


class PriceHistoryView(APIView):
    """Historical closes for one asset, for the single-asset price screen."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        asset_key = request.query_params.get("asset")
        if not asset_key:
            return Response({"detail": "asset query param required."}, status=400)
        # The window is a span of DAYS, not a row count. A shared row cap told
        # two different stories: ~one row a day out of the warehouse, but one
        # every two minutes out of the live table, where "1Y" was half a day.
        days, error = _int_param(
            request, "days", 365, clamp=(1, PRICE_HISTORY_MAX_DAYS)
        )
        if error:
            return error
        # Deliberately no `is_active` filter: a screen may deactivate a
        # candidate but never a holding, and a user still holding a delisted
        # asset must keep being able to see its history. Owner scoping is NOT
        # optional though -- an owner-minted row is somebody's house, and
        # answering for one the caller does not own hands back its name and
        # class to anyone who learns the key.
        asset = resolve_asset_key(request.user, asset_key, active_only=False)
        if asset is None:
            return Response({"detail": "Unknown asset."}, status=404)


        points, source = price_history(asset, timezone.now() - timedelta(days=days))

        # True by construction now, not inferred: the TSE branch is the only one
        # that returns a provider-verbatim Rial close, and every other branch
        # converts to the Toman every non-TSE price in this codebase is quoted in.
        unit = "Rial" if is_tse_priced(asset) else "Toman"

        symbol_key = asset.tse_symbol or asset.brs_symbol or asset.key
        integrity = SymbolIntegrity.objects.filter(symbol=symbol_key).first()
        caveats = []
        if integrity:
            if not integrity.passes_gate and integrity.reason:
                for code in integrity.reason.split(","):
                    if code and code not in caveats:
                        caveats.append(code)
            if (
                integrity.coverage_ratio
                and integrity.coverage_ratio < MIN_COVERAGE
                and "low_coverage" not in caveats
            ):
                caveats.append("low_coverage")
            if (
                integrity.max_gap_days
                and integrity.max_gap_days > MAX_FORWARD_FILL_SESSIONS
                and "price_gap_exceeded" not in caveats
            ):
                caveats.append("price_gap_exceeded")

        return Response({
            "asset": {
                "key": asset.key,
                "name": asset.name,
                "name_fa": asset.name_fa,
                "symbol": asset.tse_symbol or asset.brs_symbol or asset.key,
                "asset_class": asset.asset_class,
                "unit": unit,
            },
            "source": source,
            "caveats": caveats,
            "coverage_ratio": integrity.coverage_ratio if integrity else None,
            "points": points,
            "earliest_date": points[0]["date"] if points else None,
            "latest_date": points[-1]["date"] if points else None,
        })


class PerformanceView(APIView):
    """One-release compatibility wrapper for account-scoped performance."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        account = _scope(request)
        if account is None:
            return Response(
                {"detail": "account query param is required."}, status=400
            )
        try:
            return Response(
                account_performance(
                    account, basis=request.query_params.get("basis")
                )
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
