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

from marketdata.adjustment import FIELDS, IncompleteHistory, rebase, stale_candles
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
        skipped = []
        try:
            for symbol in symbols:
                try:
                    count = self._one(symbol, path if options["apply"] else None)
                except IncompleteHistory as exc:
                    skipped.append(f"{symbol}: {exc}")
                    continue
                rows += count
                touched += bool(count)
                if options["symbol"]:
                    self.stdout.write(f"{symbol}: {count} row(s)")
        finally:
            # Once for the whole run, also after a failure part-way: every
            # reset makes the next reader rebuild its returns.
            if options["apply"]:
                bump_price_epoch()
        for reason in skipped:
            self.stdout.write(f"not checked, {reason}")
        verb = "repaired" if options["apply"] else "would change (read-only run)"
        self.stdout.write(f"{rows} row(s) of {touched} symbol(s) {verb}; "
            f"{len(symbols) - len(skipped)} checked, {len(skipped)} not checked.")

    @transaction.atomic
    def _one(self, symbol, backup):
        if backup:
            # Hold the rows, so an ingest cannot write between our read and write.
            list(MarketCandle.objects.select_for_update().filter(symbol=symbol).values_list("pk"))
        changes = [
            change
            for timeframe in (MarketCandle.ADJUSTED, MarketCandle.UNADJUSTED)
            for change in stale_candles(symbol, timeframe)
        ]
        if backup and changes:
            self._save(backup, changes)
            rebase(changes, bump=False)
        return len(changes)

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
            for row in self._rows(handle):
                restored += MarketCandle.objects.filter(
                    symbol=row["symbol"], timeframe=row["timeframe"], date_time=row["date_time"],
                ).update(**{field: row[field] or None for field in FIELDS})
        bump_price_epoch()
        self.stdout.write(f"{restored} row(s) restored from {path}.")

    def _rows(self, handle):
        """A crash while saving leaves a cut-off tail, whose rows never changed."""
        try:
            yield from csv.DictReader(handle)
        except EOFError:
            self.stderr.write("Backup ends early; the complete part was used.")
