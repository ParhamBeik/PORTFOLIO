"""How many strangers visited, opened the example, signed up, and came back.

Four totals a day and nothing about anyone. The server never learns which
browser an event came from: the browser remembers, in its own storage, what it
has already been counted for (`frontend/src/usage.js`), so it reports each
thing once and sends no identifier.

A return is added to the day that browser FIRST came, not to today. So one
row answers "of the strangers who arrived on this day, how many were back in
their second week" without anything linking the two visits.
"""
from datetime import timedelta

from django.db.models import F, Sum

from marketdata.jalali import tehran_day

from .models import DailyUsage

WEEK_TWO = range(7, 14)  # days since the first visit


def count(event: str, days_ago: int = 0) -> None:
    day = tehran_day() - timedelta(days=days_ago)
    row, _ = DailyUsage.objects.get_or_create(day=day, event=event)
    DailyUsage.objects.filter(pk=row.pk).update(count=F("count") + 1)


def weekly(weeks: int = 8) -> list[dict]:
    """One row per seven days, newest first, ending today.

    `complete` is False while some of that week's strangers still have part of
    their second week ahead of them, so their share can only go up.
    """
    today = tehran_day()
    rows = []
    for n in range(weeks):
        end = today - timedelta(days=7 * n)
        start = end - timedelta(days=6)
        totals = dict(
            DailyUsage.objects.filter(day__range=(start, end))
            .values_list("event").annotate(total=Sum("count"))
        )
        rows.append({
            "start": start,
            "end": end,
            **{event: totals.get(event, 0) for event in DailyUsage.Event.values},
            "complete": today - end >= timedelta(days=WEEK_TWO.stop),
        })
    return rows
