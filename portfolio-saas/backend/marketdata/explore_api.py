"""Read-only company exploration over source data, without inferred fundamentals.

The stock close is a provider observation, not an adjusted return or an
accounting fact. A second provider endpoint can disagree with it; report that
disagreement instead of quietly choosing a winner.
"""

from datetime import timedelta
from collections import defaultdict
from decimal import Decimal
import re
from urllib.parse import urlparse

from django.conf import settings
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import HttpResponse
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import candles as candle_math, jalali
from .catalog import search_filter, search_text
from .codal_classification import classify_announcement
from .codal_discovery import discovery_status, promoting
from .codal_statements import balance_reconciles, income_reconciles
from .codal_storage import CodalBlockedStorage, load_artifact
from .coverage_report import classify_archive_state
from .currency import canonical_symbol
from .integrity import is_secondary_line
from .models import (
    ArchiveFetchState,
    CodalAnnouncement,
    CodalArtifact,
    CodalCandidateFact,
    CodalReport,
    CodalVerification,
    DailyStockHistory,
    GoldCurrencyHistory,
    MarketCandle,
    MarketInstrument,
    StockSymbolMetadata,
    TickSummaryCoverage,
)


def _instrument(symbol):
    return MarketInstrument.objects.filter(
        source=MarketInstrument.Source.TSETMC,
        category=MarketInstrument.Category.STOCK,
        eligible=True,
        symbol=symbol,
    ).first()


def safe_codal_link(url):
    parsed = urlparse(url or "")
    return url if parsed.scheme == "https" and parsed.hostname in {"codal.ir", "www.codal.ir"} else None


def _archived_fact(fact, report):
    extraction = fact.extraction
    artifact = extraction.artifact
    return bool(
        re.fullmatch(r"[0-9a-f]{64}", extraction.checksum_sha256)
        and extraction.checksum_sha256 == artifact.checksum_sha256
        and extraction.report_id == report.pk
        and artifact.report_id == report.pk
        and artifact.fetch_status == CodalArtifact.FetchStatus.STORED
        and artifact.s3_key
    )


def _statement_cell(fact):
    """The value sits on its label's row: column letters vary by template."""
    coordinates = fact.source_coordinates
    if not isinstance(coordinates, dict):
        return False
    address = coordinates.get("address")
    label = coordinates.get("label_address")
    row = re.compile(r"[A-Z]+([1-9][0-9]*)")
    return bool(
        isinstance(address, str) and isinstance(label, str)
        and row.fullmatch(address) and row.fullmatch(label)
        and row.fullmatch(address).group(1) == row.fullmatch(label).group(1)
        and address != label
    )


# Small issuers file in thousands of Rial or Rial; every reading is shown in
# million Rial.
_TO_MILLION_RIAL = {
    "million_rial": Decimal(1), "thousand_rial": Decimal("0.001"), "rial": Decimal("0.000001"),
}


def _million_rial(fact):
    # Fixed-point text: `str(Decimal)` can print "5E-7", or "0E-12" for a stored zero,
    # which the page and the figures check read as no number.
    return format(fact.numeric_value * _TO_MILLION_RIAL[fact.unit], "f")


def _latest_monthly_reports(symbol, start, end):
    announcements = CodalAnnouncement.objects.filter(symbol=symbol).select_related(
        "report"
    ).order_by("-date_publish", "-time_publish", "-pk")
    latest = {}
    for announcement in announcements:
        classified = classify_announcement(announcement)
        report = getattr(announcement, "report", None)
        category = classified["category"] or (report.category if report else None)
        period = classified["period_end"] or (report.period_end if report else "")
        if (category != CodalAnnouncement.Category.PRODUCTION_SALES
                or not period or not start <= period <= end or period in latest):
            continue
        latest[period] = report if (report
                                    and report.category == category
                                    and report.period_end == period) else None
    return latest


def _monthly_sales(symbol, start, end, *, latest=None):
    """Latest filing for each month wins; an unverified correction hides prior totals."""
    if latest is None:
        latest = _latest_monthly_reports(symbol, start, end)
    candidates = defaultdict(list)
    for fact in CodalCandidateFact.objects.filter(
        extraction__report_id__in=[report.pk for report in latest.values() if report],
        extraction__parser_version=settings.CODAL_PARSER_VERSION,
        verification_status=CodalVerification.RECONCILED,
        fact_code="sales.revenue",
        unit="million_rial", currency="IRR",
    ).select_related("extraction__artifact"):
        candidates[fact.extraction.report_id].append(fact)

    points = []
    for period_end, report in sorted(latest.items()):
        if report is None:
            continue
        eligible = [fact for fact in candidates[report.pk] if (
            fact.numeric_value is not None
            and fact.numeric_value >= 0
            and fact.period_end == period_end
            and fact.period_start == f"{period_end[:8]}01"
            and fact.dimensions.get("row_kind") == "total"
            and _archived_fact(fact, report)
            and isinstance(fact.source_coordinates, dict)
            and type(fact.source_coordinates.get("row")) is int
            and fact.source_coordinates["row"] > 0
            and type(fact.source_coordinates.get("column")) is int
            and fact.source_coordinates["column"] > 0
            and any(fact.source_coordinates.get(key) is not None
                    and fact.source_coordinates.get(key) != ""
                    for key in ("css", "sheet", "table", "table_index"))
        )]
        # Distinct reconciled readings of the same filing need a human review.
        if not eligible or len({fact.numeric_value for fact in eligible}) != 1:
            continue
        fact = max(eligible, key=lambda item: (item.extraction.parsed_at, item.pk))
        day = jalali.to_gregorian(period_end)
        if day is None:
            continue
        points.append({
            "date": day.isoformat(),
            "period_start_jalali": fact.period_start,
            "period_end_jalali": period_end,
            "value": _million_rial(fact),
            "source_url": safe_codal_link(report.announcement.link),
            "published_jalali": report.announcement.date_publish,
            "is_correction": report.is_correction,
            "report_id": report.pk,
            "extraction_id": fact.extraction_id,
            "artifact_id": fact.extraction.artifact_id,
            "artifact_sha256": fact.extraction.checksum_sha256,
            "source_coordinates": fact.source_coordinates,
            "verification": CodalVerification.RECONCILED,
        })
    return {
        "status": (
            "verified" if points and len(points) == len(latest)
            else "partially_verified" if points else "unavailable_unverified"
        ),
        "measure": "monthly_sales_revenue",
        "unit": "million_rial",
        "currency": "IRR",
        "latest_filing_periods": len(latest),
        "verified_periods": len(points),
        "withheld_periods": len(latest) - len(points),
        "points": points,
    }


# Every template carries these; the rest (cost of revenue, gross profit,
# borrowings, ...) are shown when the sheet has them. A bank has no gross profit.
# `income_reconciles` decides which profit lines must be there to prove the net.
_INCOME_REQUIRED = {"income.operating_revenue", "income.net_profit"}
_BALANCE_REQUIRED = {"balance.total_assets", "balance.total_liabilities", "balance.total_equity"}


def _latest_statement_reports(symbol, start, end):
    """An unprocessed source announcement still supersedes an older reading."""
    announcements = CodalAnnouncement.objects.filter(symbol=symbol).select_related("report").order_by(
        "-date_publish", "-time_publish", "-pk"
    )
    latest = {}
    for announcement in announcements:
        if re.search(r"\(\s*شرکت", announcement.title):
            continue
        classified = classify_announcement(announcement)
        period = classified["period_end"]
        if (classified["category"] != CodalAnnouncement.Category.STATEMENTS
                or not period or not start <= period <= end):
            continue
        key = (period, classified["is_consolidated"])
        if key in latest:
            continue
        report = getattr(announcement, "report", None)
        latest[key] = report if (report and report.period_end == period
                                  and report.is_consolidated is classified["is_consolidated"]
                                  # A title that does not say defers to the
                                  # statement data the extractor read.
                                  and (classified["is_audited"] is None
                                       or report.is_audited is classified["is_audited"])) else None
    return latest


def _current_readings(report, by_extraction):
    """The newest reader's figures for `report`, or an older one's until it has run.

    The previous version stays on screen while a new one works through the
    archive. Once the new one has finished this filing its word is final, also
    when that word is "not proven".
    """
    newest = settings.CODAL_STATEMENT_PARSER_VERSION
    ours = [facts for facts in by_extraction.values()
            if facts[0].extraction.parser_version == newest]
    finished = report.parser_version == newest and report.status in (
        CodalReport.Status.PARSED, CodalReport.Status.NEEDS_REVIEW, CodalReport.Status.UNSUPPORTED,
    )
    return ours if ours or finished else list(by_extraction.values())


def _income_statements(symbol, start, end, *, latest=None):
    """One issuer filing per period and scope; a newer unverified filing wins."""
    if latest is None:
        latest = _latest_statement_reports(symbol, start, end)

    candidates = defaultdict(lambda: defaultdict(list))
    for fact in CodalCandidateFact.objects.filter(
        extraction__report_id__in=[report.pk for report in latest.values() if report],
        extraction__parser_version__in=settings.CODAL_STATEMENT_SHOWN_VERSIONS,
        verification_status=CodalVerification.RECONCILED,
        fact_code__startswith="income.",
        unit__in=list(_TO_MILLION_RIAL), currency="IRR",
    ).select_related("extraction__artifact"):
        candidates[fact.extraction.report_id][fact.extraction_id].append(fact)

    points = []
    for (period_end, consolidated), report in sorted(latest.items()):
        if report is None:
            continue
        readings = []
        for facts in _current_readings(report, candidates[report.pk]):
            by_code = {fact.fact_code: fact for fact in facts}
            first = facts[0]
            scope = "consolidated" if consolidated else "standalone"
            if (len(facts) != len(by_code) or not _INCOME_REQUIRED <= set(by_code)
                    or not _archived_fact(first, report)
                    or any(fact.numeric_value is None or fact.period_end != period_end
                           or fact.period_start != first.period_start or fact.unit != first.unit
                           or fact.dimensions.get("statement_scope") != scope
                           or fact.dimensions.get("audited") is not report.is_audited
                           or not _statement_cell(fact)
                           for fact in facts)):
                continue
            values = {code: fact.numeric_value for code, fact in by_code.items()}
            if values["income.operating_revenue"] <= 0 or not income_reconciles(values):
                continue
            readings.append((first.extraction_id, by_code))
        if not readings or len({
            (_million_rial(row["income.operating_revenue"]), _million_rial(row["income.net_profit"]))
            for _, row in readings
        }) != 1:
            continue
        extraction_id, row = max(readings, key=lambda item: item[0])
        revenue = row["income.operating_revenue"]
        profit = row["income.net_profit"]
        points.append({
            "period_start_jalali": revenue.period_start,
            "period_end_jalali": period_end,
            "scope": "consolidated" if consolidated else "standalone",
            "audited": report.is_audited,
            "revenue": _million_rial(revenue),
            "net_profit": _million_rial(profit),
            "net_margin_pct": str((profit.numeric_value / revenue.numeric_value * Decimal("100")).quantize(Decimal("0.01"))),
            "net_margin_formula": "net_profit / operating_revenue * 100",
            "calculation_version": "income_margin_v1",
            "unit": "million_rial", "currency": "IRR",
            "source_url": safe_codal_link(report.announcement.link),
            "published_jalali": report.announcement.date_publish,
            "is_correction": report.is_correction,
            "report_id": report.pk,
            "extraction_id": extraction_id,
            "artifact_id": revenue.extraction.artifact_id,
            "artifact_sha256": revenue.extraction.checksum_sha256,
            "source_coordinates": {
                "revenue": revenue.source_coordinates,
                "net_profit": profit.source_coordinates,
            },
            "verification": CodalVerification.RECONCILED,
        })
    return {
        "status": (
            "verified" if points and len(points) == len(latest)
            else "partially_verified" if points else "unavailable_unverified"
        ),
        "latest_period_by_scope": {
            scope: max(period for period, consolidated in latest if consolidated is (scope == "consolidated"))
            for scope in ("standalone", "consolidated")
            if any(consolidated is (scope == "consolidated") for _, consolidated in latest)
        },
        "latest_filing_periods": len(latest),
        "verified_periods": len(points),
        "withheld_periods": len(latest) - len(points),
        "points": points,
    }


def _balance_sheets(symbol, start, end, *, latest=None):
    """Point-in-time balance readings; later unverified corrections withhold."""
    if latest is None:
        latest = _latest_statement_reports(symbol, start, end)
    candidates = defaultdict(lambda: defaultdict(list))
    for fact in CodalCandidateFact.objects.filter(
        extraction__report_id__in=[report.pk for report in latest.values() if report],
        extraction__parser_version__in=settings.CODAL_STATEMENT_SHOWN_VERSIONS,
        verification_status=CodalVerification.RECONCILED,
        fact_code__startswith="balance.",
        unit__in=list(_TO_MILLION_RIAL), currency="IRR",
    ).select_related("extraction__artifact"):
        candidates[fact.extraction.report_id][fact.extraction_id].append(fact)

    points = []
    for (period_end, consolidated), report in sorted(latest.items()):
        if report is None:
            continue
        readings = []
        for facts in _current_readings(report, candidates[report.pk]):
            by_code = {fact.fact_code: fact for fact in facts}
            first = facts[0]
            scope = "consolidated" if consolidated else "standalone"
            if (len(facts) != len(by_code) or not _BALANCE_REQUIRED <= set(by_code)
                    or not _archived_fact(first, report)
                    or any(fact.numeric_value is None or fact.period_end != period_end
                           or fact.period_start != "" or fact.unit != first.unit
                           or fact.dimensions.get("statement_scope") != scope
                           or fact.dimensions.get("audited") is not report.is_audited
                           or not _statement_cell(fact)
                           for fact in facts)):
                continue
            if not balance_reconciles({code: fact.numeric_value for code, fact in by_code.items()}):
                continue
            readings.append((first.extraction_id, by_code))
        if not readings or len({
            tuple(sorted((code, _million_rial(fact)) for code, fact in row.items()))
            for _, row in readings
        }) != 1:
            continue
        extraction_id, row = max(readings, key=lambda item: item[0])
        first = row["balance.total_assets"]
        points.append({
            "statement_kind": "balance_sheet",
            "period_end_jalali": period_end,
            "scope": "consolidated" if consolidated else "standalone",
            "audited": report.is_audited,
            "values": {code.removeprefix("balance."): _million_rial(row[code])
                       for code in sorted(row)},
            "unit": "million_rial", "currency": "IRR",
            "source_url": safe_codal_link(first.extraction.artifact.source_url),
            "published_jalali": report.announcement.date_publish,
            "is_correction": report.is_correction,
            "report_id": report.pk,
            "extraction_id": extraction_id,
            "artifact_id": first.extraction.artifact_id,
            "artifact_sha256": first.extraction.checksum_sha256,
            "source_coordinates": {code.removeprefix("balance."): row[code].source_coordinates
                                   for code in sorted(row)},
            "verification": CodalVerification.RECONCILED,
        })
    return {
        "status": (
            "verified" if points and len(points) == len(latest)
            else "partially_verified" if points else "unavailable_unverified"
        ),
        "latest_period_by_scope": {
            scope: max(period for period, consolidated in latest if consolidated is (scope == "consolidated"))
            for scope in ("standalone", "consolidated")
            if any(consolidated is (scope == "consolidated") for _, consolidated in latest)
        },
        "latest_filing_periods": len(latest),
        "verified_periods": len(points),
        "withheld_periods": len(latest) - len(points),
        "points": points,
    }


class StockSearchView(APIView):
    def get(self, request):
        typed = request.query_params.get("q", "")
        query = search_text(typed)
        if len(query) > 100:
            raise ValidationError({"q": "Search must be 100 characters or fewer."})
        rows = MarketInstrument.objects.filter(
            source=MarketInstrument.Source.TSETMC,
            category=MarketInstrument.Category.STOCK,
            eligible=True,
        )
        order = ["symbol"]
        if query:
            rows = rows.filter(search_filter(typed, "symbol", "name"))
            # Closest match first, THEN alphabetical. Plain A-to-Z cut at 30
            # dropped فولاد from its own search: thirty companies with "فولاد"
            # in the name have tickers that sort before it.
            rows = rows.annotate(rank=Case(
                When(symbol=query, then=Value(0)),
                When(symbol__startswith=query, then=Value(1)),
                When(symbol__icontains=query, then=Value(2)),
                default=Value(3), output_field=IntegerField(),
            ))
            order = ["rank", "symbol"]
        return Response([
            {"symbol": row.symbol, "name": row.name, "isin": row.isin}
            for row in rows.order_by(*order)[:30]
        ])


class StockDossierView(APIView):
    WINDOWS = {90, 365, 1825, 3650}

    def get(self, request, symbol):
        instrument = _instrument(symbol)
        if instrument is None:
            raise NotFound("No eligible TSE stock with this symbol was found.")
        try:
            days = int(request.query_params.get("days", "365"))
        except ValueError as exc:
            raise ValidationError({"days": "Choose 90, 365, 1825, or 3650 days."}) from exc
        if days not in self.WINDOWS:
            raise ValidationError({"days": "Choose 90, 365, 1825, or 3650 days."})

        end = jalali.tehran_day()
        start = jalali.from_gregorian(end - timedelta(days=days))
        end_jalali = jalali.from_gregorian(end)
        tomorrow_jalali = jalali.from_gregorian(end + timedelta(days=1))
        window = DailyStockHistory.objects.filter(
            symbol=symbol, date__gte=start, date__lte=end_jalali, pl__gt=0,
        )
        # A halted or closed day is padded with the last price and no volume
        # or trades (`calendars.symbol_halt_days`). Nothing printed, so it is
        # not a close: drawn, 12 halted days of فولاد read as a flat price.
        traded = Q(tvol__gt=0) | Q(tno__gt=0)
        closes = list(window.filter(traded).order_by("date").values_list("date", "pl"))
        halted_days = window.exclude(traded).count()
        points = [
            {"date": jalali.to_gregorian(day).isoformat(), "jalali_date": day, "close_rial": str(close)}
            for day, close in closes if jalali.to_gregorian(day) is not None
        ]

        # Match only the same unadjusted close on the same source-native day.
        # A mismatch is a visible quality flag; it does not rewrite either row.
        candles = {}
        for day, price in MarketCandle.objects.filter(
                symbol=symbol, timeframe=MarketCandle.UNADJUSTED,
                date_time__gte=start, date_time__lt=tomorrow_jalali,
            ).values_list("date_time", "close_price"):
            candles.setdefault(day.split(" ")[0], []).append(price)
        paired = [
            (day, close, [price for price in candles[day] if price > 0])
            for day, close in closes if day in candles and any(price > 0 for price in candles[day])
        ]
        mismatched = sum(
            1 for _, close, day_candles in paired
            if any(candle > 0 and abs(close - candle) / close > 0.01 for candle in day_candles)
        )

        metadata = StockSymbolMetadata.objects.filter(l18=symbol).order_by("-updated_at").first()
        sector = metadata.sector if metadata and metadata.sector else instrument.provider_group
        sector_source = (
            "symbol_metadata" if metadata and metadata.sector else
            "instrument_catalog" if instrument.provider_group else "unavailable"
        )
        sector_observed_at = (
            metadata.updated_at if sector_source == "symbol_metadata" else
            instrument.updated_at if sector_source == "instrument_catalog" else None
        )
        states = {
            row.endpoint: row
            for row in ArchiveFetchState.objects.filter(
                symbol=symbol,
                endpoint__in=[
                    ArchiveFetchState.Endpoint.STOCK_HISTORY_UNADJUSTED,
                    ArchiveFetchState.Endpoint.STOCK_CANDLE_UNADJUSTED,
                    ArchiveFetchState.Endpoint.CODAL_ANNOUNCEMENTS,
                ],
            )
        }
        disclosures = CodalAnnouncement.objects.filter(symbol=symbol).order_by(
            "-date_publish", "-time_publish"
        )[:8]
        return Response({
            "company": {
                "symbol": instrument.symbol,
                "name": metadata.l30 if metadata else instrument.name,
                "isin": metadata.isin if metadata else instrument.isin,
                "sector": sector,
                "sector_source": sector_source,
                "sector_observed_at": sector_observed_at.isoformat() if sector_observed_at else None,
                "subsector": metadata.sector_sub if metadata else "",
                "metadata_updated_at": metadata.updated_at.isoformat() if metadata else None,
            },
            "price": {
                "source": "TSETMC daily stock history via BrsApi",
                "series": "unadjusted_last_trade_close",
                "unit": "Rial per share",
                "days_requested": days,
                "points": points,
                "first_date": points[0]["jalali_date"] if points else None,
                "last_date": points[-1]["jalali_date"] if points else None,
                "halted_days": halted_days,
                "paired_candle_days": len(paired),
                "candle_disagreements_over_1pct": mismatched,
                "quality": "cross_source_disagreement" if mismatched else "provider_reported_unreconciled",
            },
            "coverage": [
                *({
                    "endpoint": endpoint,
                    # The one classifier Ops uses. `verified_complete` alone reads a
                    # re-armed or quota-parked job that owes no rows as incomplete.
                    "status": classify_archive_state(states[endpoint]) if endpoint in states else "not_tried",
                    "stored_rows": states[endpoint].stored_rows if endpoint in states else 0,
                    "missing_rows": states[endpoint].missing_rows if endpoint in states else None,
                    "verified_complete": states[endpoint].verified_complete if endpoint in states else False,
                    "last_success_at": (
                        states[endpoint].last_success_at.isoformat()
                        if endpoint in states and states[endpoint].last_success_at else None
                    ),
                }
                for endpoint in (
                    ArchiveFetchState.Endpoint.STOCK_HISTORY_UNADJUSTED,
                    ArchiveFetchState.Endpoint.STOCK_CANDLE_UNADJUSTED,
                    *(() if promoting() else (ArchiveFetchState.Endpoint.CODAL_ANNOUNCEMENTS,)),
                )),
                *([_codal_discovery_coverage(symbol)] if promoting() else []),
            ],
            "disclosures": [
                {
                    "title": row.title,
                    "published_jalali": row.date_publish,
                    "category": row.doc_type.replace("_", " ").title() if row.doc_type else "Unclassified",
                    "category_basis": row.classified_by if row.doc_type else "none",
                    "source_url": safe_codal_link(row.link),
                    "metric_status": "unverified",
                }
                for row in disclosures
            ],
            "financial_metrics": _income_statements(
                symbol, start, end_jalali, latest=(latest_reports := _latest_statement_reports(symbol, start, end_jalali)),
            ),
            "balance_sheet": _balance_sheets(symbol, start, end_jalali, latest=latest_reports),
            "monthly_sales": _monthly_sales(symbol, start, end_jalali),
        })


class CandleView(APIView):
    """Candles for one share, fund, currency, gold or crypto symbol.

    `step`: day, week, month, or 5m, 15m, 60m for one day whose trades are stored.
    Worked out on request from stored rows; see `marketdata.candles`.
    """

    STEPS = (*candle_math.PERIODS, *candle_math.MINUTES)
    SERIES = {"adjusted": MarketCandle.ADJUSTED, "unadjusted": MarketCandle.UNADJUSTED}
    HELD_BACK = "Adjusted prices are held back until the stored ones are repaired."

    def get(self, request, symbol):
        step = request.query_params.get("step", "week")
        if step not in self.STEPS:
            raise ValidationError({"step": f"Choose one of: {', '.join(self.STEPS)}."})
        series = request.query_params.get("series")
        if series is not None and series not in self.SERIES:
            raise ValidationError({"series": "Choose adjusted or unadjusted."})

        instrument = MarketInstrument.objects.filter(
            source=MarketInstrument.Source.TSETMC,
            category__in=[MarketInstrument.Category.STOCK, MarketInstrument.Category.ETF],
            eligible=True, symbol=symbol,
        ).first()
        if step in candle_math.MINUTES:
            return Response(self._in_day(request, instrument, step, series))

        today = jalali.tehran_day()
        since = self._since(request, step, today)
        until = jalali.from_gregorian(today)
        held_back = None
        if instrument is not None:
            head = self._share_head(instrument, series or "unadjusted")
            if series == "adjusted" and head["board"] != "main":
                # Their rows are stored under the adjusted name with raw prices.
                raise ValidationError({
                    "series": "Block and odd-lot boards have no adjusted prices.",
                })
            # Switched on only after the stored adjusted rows are repaired.
            if series == "adjusted" and not settings.ADJUSTED_CANDLE_REBASE:
                held_back = self.HELD_BACK
        if held_back:
            sessions, left_out = [], []
        elif instrument is not None:
            sessions, left_out = candle_math.share_sessions(
                symbol, self.SERIES[head["series"]], since, until,
            )
        else:
            if series is not None:
                raise ValidationError({"series": "Only shares and funds have adjusted prices."})
            symbol = canonical_symbol(symbol)
            newest = GoldCurrencyHistory.objects.filter(symbol=symbol).order_by("-date").first()
            if newest is None:
                raise NotFound("No stored prices for this symbol were found.")
            unit, currency = candle_math.unit_label(newest.unit)
            head = {
                "symbol": symbol, "name": newest.name, "kind": "currency_gold_crypto",
                "board": None, "main_symbol": None, "series": "quoted",
                "unit": unit, "currency": currency, "volume_unit": None,
            }
            sessions, left_out = candle_math.quote_sessions(
                symbol, newest.unit, since, until, step,
            )
        return Response({
            **head,
            "step": step,
            "held_back": held_back,
            "stored_through": sessions[-1][0] if sessions else None,
            # Days the warehouse judged wrong, or quoted in another unit or size.
            "left_out_days": left_out,
            "candles": candle_math.group_sessions(sessions, step, today),
        })

    @staticmethod
    def _since(request, step, today):
        """First Jalali day to read: a whole period, never a cut-off one."""
        raw = request.query_params.get("days", "365")
        # A daily candle for every stored day is over a megabyte.
        if raw == "all" and step != "day":
            return None
        if not raw.isascii() or not raw.isdigit() or int(raw) not in StockDossierView.WINDOWS:
            raise ValidationError({
                "days": "Choose 90, 365, 1825, or 3650 days; week and month also take all.",
            })
        start, _ = candle_math.period_bounds(today - timedelta(days=int(raw)), step)
        return jalali.from_gregorian(start)

    @staticmethod
    def _share_head(instrument, series):
        symbol = instrument.symbol
        # The block and odd-lot boards are symbols of their own (فولاد2), so
        # their trades never reach the main line's candles.
        secondary = is_secondary_line(symbol)
        return {
            "symbol": symbol,
            "name": instrument.name,
            "kind": "fund" if instrument.category == MarketInstrument.Category.ETF else "share",
            "board": "block_or_odd_lot" if secondary else "main",
            "main_symbol": symbol[:-1].strip() if secondary else symbol,
            "series": series,
            "unit": "Rial per share",
            "currency": "IRR",
            "volume_unit": "shares",
        }

    def _in_day(self, request, instrument, step, series):
        if instrument is None:
            raise NotFound("In-day candles exist only for eligible TSE shares and funds.")
        if series == "adjusted":
            raise ValidationError({"series": "In-day candles are unadjusted: they come from the trades."})
        symbol = instrument.symbol
        days = candle_math.trade_days(symbol)
        asked = request.query_params.get("day")
        day = jalali.normalize_jalali(asked) if asked else (days[-1] if days else None)
        if day is not None and not jalali.is_jalali(day):
            raise ValidationError({"day": "Give one day as YYYY-MM-DD."})
        # A few symbols have no complete list yet; for them the one day is asked directly.
        listed = TickSummaryCoverage.objects.filter(symbol=symbol).exists()
        rows = candle_math.in_day_rows(symbol, day) if day and (day in days or not listed) else []
        return {
            **self._share_head(instrument, "unadjusted"),
            "step": step,
            "day": day,
            "day_stored": bool(rows),
            "stored_days": days,
            "stored_days_complete": listed,
            "daily_check": candle_math.daily_check(symbol, day, rows),
            "candles": candle_math.group_minutes(
                rows, day, candle_math.MINUTES[step], jalali.tehran_now(),
            ),
        }


def _codal_discovery_coverage(symbol):
    """The filing list's coverage once codal.ir writes it: crawl days, market-wide.

    codal.ir is crawled by publication day, not per symbol, so "complete" means
    every crawled day reconciled against codal.ir's own total -- and every
    crawled letter promoted: under a narrower `CODAL_HISTORY_DOCUMENTS` the
    older filings are held back on purpose, so the list is partial by design.
    """
    crawl = discovery_status()
    scope = settings.CODAL_HISTORY_DOCUMENTS
    complete = (bool(crawl["days"]) and crawl["complete"] == crawl["days"]
                and crawl["reached_oldest"] and crawl["reached_today"] and scope == "all")
    return {
        "endpoint": ArchiveFetchState.Endpoint.CODAL_ANNOUNCEMENTS,
        "status": "not_tried" if not crawl["days"] else "complete" if complete else "partial",
        "stored_rows": CodalAnnouncement.objects.filter(symbol=symbol).count(),
        "missing_rows": None,
        "verified_complete": complete,
        "last_success_at": crawl["last_success_at"],
        "source": "codal.ir",
        "crawled_from": crawl["oldest"],
        "history_documents": scope,
    }


class StockEvidenceView(APIView):
    """Download only an archived filing still backing a visible, verified figure."""

    def get(self, request, symbol, extraction_id):
        if _instrument(symbol) is None:
            raise NotFound("No eligible TSE stock with this symbol was found.")
        try:
            days = int(request.query_params.get("days", "365"))
        except ValueError as exc:
            raise ValidationError({"days": "Choose 90, 365, 1825, or 3650 days."}) from exc
        if days not in StockDossierView.WINDOWS:
            raise ValidationError({"days": "Choose 90, 365, 1825, or 3650 days."})

        end = jalali.tehran_day()
        start, end_jalali = (
            jalali.from_gregorian(end - timedelta(days=days)),
            jalali.from_gregorian(end),
        )
        visible = (
            _monthly_sales(symbol, start, end_jalali)["points"]
            + _income_statements(symbol, start, end_jalali)["points"]
            + _balance_sheets(symbol, start, end_jalali)["points"]
        )
        point = next((row for row in visible if row["extraction_id"] == extraction_id), None)
        if point is None:
            raise NotFound("This extraction no longer backs a verified figure in this window.")
        artifact = CodalArtifact.objects.filter(pk=point["artifact_id"]).first()
        if artifact is None or artifact.checksum_sha256 != point["artifact_sha256"]:
            raise NotFound("The archived source for this figure is unavailable.")
        try:
            content = load_artifact(artifact)
        except CodalBlockedStorage:
            return Response({"detail": "The archived filing could not pass its integrity check or is temporarily unavailable."}, status=503)

        if content.startswith(b"%PDF-"):
            extension, content_type = "pdf", "application/pdf"
        elif content.startswith(b"PK\x03\x04"):
            extension, content_type = "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif content.startswith(b"\xd0\xcf\x11\xe0"):
            extension, content_type = "xls", "application/vnd.ms-excel"
        elif content[:2048].lstrip().lower().startswith((b"<html", b"<!doctype html")):
            extension, content_type = "html", "text/html; charset=utf-8"
        else:
            extension, content_type = "bin", "application/octet-stream"
        response = HttpResponse(content, content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="codal-artifact-{artifact.pk}.{extension}"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Archive-SHA256"] = artifact.checksum_sha256
        return response
