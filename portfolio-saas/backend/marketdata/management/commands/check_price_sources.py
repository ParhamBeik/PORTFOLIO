"""Compare a sample of stored prices with sources that are not our supplier.

Read-only: it writes no row and spends none of the supplier's allowance. Each
type uses its own outside source, and a source that does not answer is reported
as "not checked", never as a match.

    stock, fund  the exchange's own daily record (raw close, and day-to-day move
                 of the adjusted candles)
    index        the exchange's own index history
    currency     Bonbast street rates, archived daily on GitHub (toman)
    crypto       Nobitex daily closes (toman); our history comes from Wallex

Stocks are compared in rial, everything else in toman. The same `--seed` draws
the same sample, so two runs can be compared.
"""
import json
import random
from datetime import date, timedelta

from django.core.management.base import BaseCommand

from marketdata import jalali
from marketdata.adjustment import REFERENCE_RELIABLE_FROM, adjustment_factors, stored_days
from marketdata.integrity import is_secondary_line
from marketdata.models import (
    DailyStockHistory,
    GoldCurrencyHistory,
    MarketCandle,
    MarketDailyBar,
    MarketIndexData,
    MarketInstrument,
    StockSymbolMetadata,
)
from marketdata.sources import nobitex, tsetmc_direct
from marketdata.sources.http import SourceError, fetch

BONBAST_URL = (
    "https://raw.githubusercontent.com/SamadiPour/rial-exchange-rates-archive/"
    "data/gregorian_all.min.json"
)
#: stored symbol -> (Bonbast key, units of the currency Bonbast quotes per ours)
BONBAST = {
    "USD": ("usd", 1), "EUR": ("eur", 1), "GBP": ("gbp", 1), "AED": ("aed", 1),
    "CHF": ("chf", 1), "CAD": ("cad", 1), "AUD": ("aud", 1), "CNY": ("cny", 1),
    "JPY": ("jpy", 0.1),  # Bonbast quotes 10 yen, we store 100.
    "IR_COIN_EMAMI": ("emami1", 1), "IR_COIN_BAHAR": ("azadi1", 1),
    "IR_COIN_HALF": ("azadi1_2", 1), "IR_COIN_QUARTER": ("azadi1_4", 1),
}
#: Largest accepted difference. The exchange is the origin record, so 0.05%
#: only covers rounding; the others are different markets on the same day.
TOLERANCE = {"raw": 0.0005, "adjusted": 0.006, "index": 0.0005, "currency": 0.05, "crypto": 0.05}


def agrees(ours, theirs, tolerance) -> bool:
    return abs(ours / theirs - 1) <= tolerance


class Command(BaseCommand):
    help = "Read-only: compare a sample of stored prices with independent sources."

    def add_arguments(self, parser):
        parser.add_argument("--sample", type=int, default=12, help="Symbols per type.")
        parser.add_argument("--seed", type=int, default=14051002)
        parser.add_argument("--days", type=int, default=0,
                            help="Only compare the last N days (default: all stored days).")
        parser.add_argument("--json", action="store_true")

    def handle(self, *args, **options):
        self.pick = random.Random(options["seed"])
        self.size = options["sample"]
        self.since = jalali.days_ago(options["days"]) if options["days"] else ""
        self.result = {}
        for kind, check in (
            ("stock", lambda: self._shares(MarketInstrument.Category.STOCK, "stock")),
            ("fund", lambda: self._shares(MarketInstrument.Category.ETF, "fund")),
            ("index", self._index),
            ("currency", self._currency),
            ("crypto", self._crypto),
        ):
            try:
                check()
            except SourceError as exc:
                self._row(kind)["not_checked"].append(str(exc))
        if options["json"]:
            self.stdout.write(json.dumps(self.result, ensure_ascii=False))
            return
        for kind, row in self.result.items():
            self.stdout.write(
                f"{kind:16} compared {row['compared']:>7}  matched {row['matched']:>7}  "
                f"mismatched {row['compared'] - row['matched']:>6}  symbols {row['symbols']}"
            )
            for example in row["examples"]:
                self.stdout.write(f"    {example}")
            for reason in row["not_checked"]:
                self.stdout.write(f"    not checked: {reason}")

    def _row(self, kind):
        return self.result.setdefault(kind, {
            "compared": 0, "matched": 0, "symbols": 0, "examples": [], "not_checked": [],
        })

    def _compare(self, kind, symbol, pairs, tolerance):
        """`pairs` is `(day, ours, theirs, tolerance or None)`."""
        row = self._row(kind)
        row["symbols"] += 1
        shown = False
        for day, ours, theirs, own in pairs:
            if day < self.since or not theirs:
                continue
            row["compared"] += 1
            if agrees(float(ours), float(theirs), own or tolerance):
                row["matched"] += 1
            elif not shown and len(row["examples"]) < 5:
                shown = True
                row["examples"].append(f"{symbol} {day}: ours {float(ours):g}, theirs {theirs:g}")

    def _shares(self, category, kind):
        codes = dict(
            StockSymbolMetadata.objects.exclude(ins_code=None).values_list("l18", "ins_code")
        )
        listed = MarketInstrument.objects.filter(
            source=MarketInstrument.Source.TSETMC, category=category, eligible=True,
        ).order_by("symbol").values_list("symbol", flat=True)
        names = [s for s in listed if s in codes and not is_secondary_line(s)]
        for symbol in self.pick.sample(names, min(self.size, len(names))):
            try:
                rows = tsetmc_direct.fetch_daily_history(codes[symbol])
            except SourceError as exc:
                self._row(f"{kind} raw")["not_checked"].append(f"{symbol}: {exc}")
                continue
            theirs = {tsetmc_direct._deven_to_jalali(r["dEven"]): r for r in rows}
            stored = DailyStockHistory.objects.filter(symbol=symbol, pl__gt=0)
            self._compare(f"{kind} raw", symbol, (
                (day, last, theirs[day]["pDrCotVal"], None)
                for day, last in stored.values_list("date", "pl") if day in theirs
            ), TOLERANCE["raw"])
            self._compare(f"{kind} adjusted", symbol, self._moves(symbol, theirs), TOLERANCE["adjusted"])

    def _moves(self, symbol, theirs):
        """Day-to-day ratio of our adjusted candles beside the exchange's own."""
        # Days their answer left out come from us, or the gap reads as an event.
        days = {day: (close, reference) for day, close, reference in stored_days(symbol)}
        days.update({day: (r["pClosing"], r["priceYesterday"]) for day, r in theirs.items()})
        factors = adjustment_factors((day, *prices) for day, prices in days.items())
        closes = [
            (day[:10], float(close))
            for day, close in MarketCandle.objects.filter(
                symbol=symbol, timeframe=MarketCandle.ADJUSTED, close_price__gt=0,
            ).order_by("date_time").values_list("date_time", "close_price")
            if day >= REFERENCE_RELIABLE_FROM and day[:10] in theirs
        ]
        for (before, first), (after, second) in zip(closes, closes[1:]):
            start = theirs[before]["pDrCotVal"] * factors[before]
            if start:
                expected = theirs[after]["pDrCotVal"] * factors[after] / start
                # Stored prices are whole rials, which matters for a 20-rial share.
                yield after, second / first, expected, TOLERANCE["adjusted"] + 2 / min(first, second)

    def _index(self):
        theirs = tsetmc_direct.fetch_index_closes()
        ours = dict(
            MarketIndexData.objects.filter(index_overall__gt=0)
            .order_by("date", "time").values_list("date", "index_overall")
        )
        self._compare("index", "TEDPIX", (
            (day, value, theirs[day], None) for day, value in ours.items() if day in theirs
        ), TOLERANCE["index"])
        # A stored day the exchange never opened cannot match, and must not vanish.
        extra = [day for day in ours if day >= self.since and min(theirs) <= day <= max(theirs) and day not in theirs]
        if extra:
            self._row("index")["examples"].append(
                f"{len(extra)} stored day(s) on which the exchange was shut, latest {max(extra)}")

    def _currency(self):
        archive = fetch(BONBAST_URL, origin="bonbast_archive", timeout=(5, 60))
        theirs = {}
        for day, quotes in archive.items():
            theirs[jalali.from_gregorian(date(*map(int, day.split("/"))))] = quotes
        for symbol, (key, scale) in BONBAST.items():
            ours = GoldCurrencyHistory.objects.filter(symbol=symbol, close_price__gt=0)
            self._compare("currency", symbol, (
                (day, float(close) * scale, (quote["buy"] + quote["sell"]) / 2, None)
                for day, close in ours.values_list("date", "close_price")
                if (quote := theirs.get(day, {}).get(key)) and quote.get("buy") and quote.get("sell")
            ), TOLERANCE["currency"])

    def _crypto(self):
        end = jalali.tehran_now()
        start = end - timedelta(days=100)
        first = jalali.from_gregorian(start.date())
        bars = MarketDailyBar.objects.filter(asset_class="crypto", date__gte=first, close_price__gt=0)
        names = sorted({s for s in bars.values_list("symbol", flat=True).distinct() if s.isascii()})
        for symbol in self.pick.sample(names, min(self.size, len(names))):
            try:
                theirs = nobitex.fetch_daily_closes(symbol, start, end)
            except SourceError as exc:
                self._row("crypto")["not_checked"].append(f"{symbol}: {exc}")
                continue
            if not theirs:
                self._row("crypto")["not_checked"].append(f"{symbol}: not listed on Nobitex")
                continue
            self._compare("crypto", symbol, (
                (day, close, theirs[day], None)
                for day, close in bars.filter(symbol=symbol).values_list("date", "close_price")
                if day in theirs
            ), TOLERANCE["crypto"])

