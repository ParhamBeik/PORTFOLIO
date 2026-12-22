"""Fill in the past-day differences of an opening corrected before they were kept.

Correcting an opening stores, with the revision, how far each recorded daily
total was off. A correction made before that existed has none, so the chart
steps on the day it was made; editing the entry again would only add an equal
and opposite step.

    python manage.py correct_past_totals --entry 182                 # prints only
    python manage.py correct_past_totals --entry 182 --commit

Only days that provably held the entry are filled. `--since 2026-02-04` starts
earlier, for when the operator knows the asset was already counted. Days a
revision already has are never changed, so running it twice adds nothing.
"""
from datetime import date, datetime
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from portfolio.models import Asset, LedgerEntry
from portfolio.services.price_history import correction_history


def _position(state):
    asset = Asset.objects.get(pk=state["asset_id"])
    return asset, Decimal(state["quantity_atomic"] or 0) / asset.quantity_scale


class Command(BaseCommand):
    help = "Fill in missing past-day differences of a corrected opening. Dry run by default."

    def add_arguments(self, parser):
        parser.add_argument("--entry", type=int, required=True)
        parser.add_argument("--since", type=date.fromisoformat, help="YYYY-MM-DD, Gregorian")
        parser.add_argument("--commit", action="store_true", help="Write. Without it, only print.")

    @transaction.atomic
    def handle(self, *args, entry, since, commit, **options):
        row = LedgerEntry.all_objects.select_for_update(of=("self",)).filter(pk=entry).first()
        if row is None:
            raise CommandError(f"No ledger entry {entry}.")
        current = {
            "kind": row.kind, "account_id": row.account_id, "asset_id": row.asset_id,
            "quantity_atomic": row.quantity_atomic, "updated_at": row.updated_at.isoformat(),
        }
        states = [*row.revisions, current]
        revisions = [dict(revision) for revision in row.revisions]
        added = 0
        for index, revision in enumerate(revisions):
            # A removal keeps no position; the next full state has it.
            after = next(s for s in states[index + 1:] if "asset_id" in s)
            if "asset_id" not in revision or not (
                revision["kind"] == after["kind"] == LedgerEntry.Kind.OPENING_POSITION
                and revision["account_id"] == after["account_id"]
            ):
                continue
            was, now = _position(revision), _position(after)
            if was == now or was[0].is_house or now[0].is_house:
                continue
            stamp = states[index + 1].get("updated_at")
            if not stamp:
                self.stdout.write(f"Revision {index + 1}: no record of when it was corrected. Skipped.")
                continue
            if revision["account_id"] != row.account_id:
                self.stdout.write(f"Revision {index + 1}: the entry was moved since. Skipped.")
                continue
            self.stdout.write(
                f"Revision {index + 1}: {was[1].normalize():f} {was[0].key} -> "
                f"{now[1].normalize():f} {now[0].key}, corrected at {stamp}"
            )
            existing = revision.get("history") or {}
            history = correction_history(
                row, states=states[:index + 1], was=was, now=now,
                at=datetime.fromisoformat(stamp), since=since,
            )
            fresh = {day: amount for day, amount in history.items() if day not in existing}
            for day, amount in fresh.items():
                self.stdout.write(f"  {day}  {int(amount):+,} Toman")
            self.stdout.write(f"  {len(fresh)} day(s) to add, {len(existing)} already there")
            revision["history"] = {**fresh, **existing}
            added += len(fresh)
        if not added:
            self.stdout.write("Nothing to add.")
        elif commit:
            # `update`, not `save`: `updated_at` dates the correction itself.
            LedgerEntry.all_objects.filter(pk=row.pk).update(revisions=revisions)
            self.stdout.write(self.style.SUCCESS(f"Wrote {added} day(s)."))
        else:
            self.stdout.write(self.style.WARNING("Dry run: nothing written. Add --commit to write."))
