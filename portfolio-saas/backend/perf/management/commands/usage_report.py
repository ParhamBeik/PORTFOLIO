"""Print weekly totals of strangers, example openings, sign-ups and week-two returns."""
from django.core.management.base import BaseCommand

from perf.usage import weekly


class Command(BaseCommand):
    help = "How many strangers visited, tried the example, signed up, and came back in week two."

    def add_arguments(self, parser):
        parser.add_argument("--weeks", type=int, default=8)

    def handle(self, *args, weeks, **options):
        self.stdout.write(f"{'week':<25}{'visited':>9}{'example':>9}{'signed up':>11}{'back in week two':>18}")
        for row in weekly(weeks):
            share = f" ({row['returned'] / row['visit']:.0%})" if row["visit"] else ""
            back = f"{row['returned']}{share}{'' if row['complete'] else ' so far'}"
            self.stdout.write(
                f"{row['start']} to {row['end'].strftime('%m-%d'):<11}{row['visit']:>9}{row['demo']:>9}"
                f"{row['signup']:>11}{back:>18}"
            )
        self.stdout.write("Counted once per browser. Two browsers are two visitors; blocked scripts are none.")
