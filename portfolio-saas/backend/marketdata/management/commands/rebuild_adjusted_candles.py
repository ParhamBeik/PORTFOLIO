"""Repair adjusted (and unadjusted) share candles from the stored raw history.

Read-only by default: it prints how many rows contradict the raw daily history.
`--apply` needs `--backup FILE`; every row is saved there, as it was, before it
is changed, and `--restore FILE` puts them back. No request leaves the server.
"""
import csv
import gzip
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from marketdata.adjustment import FIELDS, rebase, stale_candles
from marketdata.models import MarketCandle
from portfolio.services.returns import bump_price_epoch

COLUMNS = ["id", "symbol", "timeframe", "date_time", *FIELDS]


class Command(BaseCommand):
    help = "Report, and with --apply repair, share candles that contradict the raw history."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", action="append", default=[])
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--backup", help="New .csv.gz file for the original rows.")
        parser.add_argument("--restore", help="Backup file whose rows should be put back.")

    def handle(self, *args, **options):
        if options["restore"]:
            return self._restore(options["restore"])
        path = options["backup"]
        if options["apply"] and not path:
            raise CommandError("--apply needs --backup FILE for the original rows.")
        if options["apply"] and os.path.exists(path):
            raise CommandError(f"{path} exists; refusing to overwrite a backup.")

        symbols = options["symbol"] or list(
            MarketCandle.objects.order_by("symbol").values_list("symbol", flat=True).distinct()
        )
        rows = touched = 0
        for symbol in symbols:
            changes = [
                change
                for timeframe in (MarketCandle.ADJUSTED, MarketCandle.UNADJUSTED)
                for change in stale_candles(symbol, timeframe)
            ]
            if not changes:
                continue
            if options["apply"]:
                self._save(path, changes)
                rebase(changes)
            rows += len(changes)
            touched += 1
            if options["symbol"]:
                self.stdout.write(f"{symbol}: {len(changes)} row(s)")
        verb = "repaired" if options["apply"] else "would change (read-only run)"
        self.stdout.write(f"{rows} row(s) of {touched} symbol(s) {verb}; {len(symbols)} checked.")

    def _save(self, path, changes):
        """Append the originals and force them to disk before anything changes."""
        with open(path, "ab") as raw:
            fresh = raw.tell() == 0
            with gzip.open(raw, "wt", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                if fresh:
                    writer.writerow(COLUMNS)
                for candle, _values in changes:
                    writer.writerow([getattr(candle, column) for column in COLUMNS])
            raw.flush()
            os.fsync(raw.fileno())

    @transaction.atomic
    def _restore(self, path):
        restored = 0
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                restored += MarketCandle.objects.filter(
                    symbol=row["symbol"], timeframe=row["timeframe"], date_time=row["date_time"],
                ).update(**{field: row[field] or None for field in FIELDS})
        bump_price_epoch()
        self.stdout.write(f"{restored} row(s) restored from {path}.")
