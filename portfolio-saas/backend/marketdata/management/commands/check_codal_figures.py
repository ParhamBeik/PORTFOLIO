"""How many of the company figures we show from Codal filings are right.

Takes a repeatable random sample of the figures on the stock page, reads each
saved original again with a separate reader (`marketdata/codal_accuracy.py`) and
compares value, sign, scale, period and consolidated/parent-only. Then it applies
sums that need no second source, and compares filings that state the same period.

Safe beside the live database: the session is read-only, each query has a time
limit, rows come in small batches, and the whole run stops itself. It reads the
saved originals from our own storage and never contacts codal.ir.

    manage.py check_codal_figures --per 50 --seed 1
"""
import signal
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from itertools import zip_longest
from math import sqrt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, OperationalError, connection
from django.db.models import CharField, F, TextField, Value
from django.db.models.functions import MD5, Cast, Concat

from marketdata import explore_api
from marketdata.codal_accuracy import (
    RIGHT, UNCONFIRMED, WRONG, difference, grade, number, read_page, sums,
)
from marketdata.codal_storage import CodalBlockedStorage, is_origin_notice, load_artifact
from marketdata.jalali import is_jalali
from marketdata.models import (
    CodalAnnouncement, CodalArtifact, CodalCandidateFact, CodalReport, CodalVerification,
)

_BATCH = 50
# Filings looked at per figure wanted, before a rare period length is left short.
_SCAN_FACTOR = 100
# A statement page is about 0.2 MB; anything far larger is not worth the live server's time.
_MAX_BYTES = 5_000_000
_MAX_SLOW_QUERIES = 3
_EXAMPLES = 5

_Category = CodalAnnouncement.Category
# What must be stored before the page can show the statement at all.
_ANCHORS = {
    "income": "income.net_profit",
    "balance": "balance.total_assets",
    "monthly_sales": "sales.revenue",
}
_KINDS = {
    _Category.STATEMENTS: {"income": (3, 6, 9, 12), "balance": (3, 6, 9, 12)},
    _Category.PRODUCTION_SALES: {"monthly_sales": (1,)},
}


class _OutOfTime(KeyboardInterrupt):
    """The run's own time limit.

    A KeyboardInterrupt, so psycopg cancels the running query on the server, and
    so no `except Exception` on the way up can swallow it.
    """


@contextmanager
def _time_limit(seconds):
    def stop(*_):
        raise _OutOfTime

    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@contextmanager
def _read_only(timeout_ms):
    with connection.cursor() as cursor:
        cursor.execute("SET default_transaction_read_only = on")
        cursor.execute("SET statement_timeout = %s", [timeout_ms])
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("RESET default_transaction_read_only")
                cursor.execute("RESET statement_timeout")
        except DatabaseError:
            connection.close()  # never hand a restricted session back


def _versions(category):
    if category == _Category.STATEMENTS:
        return settings.CODAL_STATEMENT_SHOWN_VERSIONS
    return (settings.CODAL_PARSER_VERSION,)


def _withheld(report):
    if report.error_code == "statement_tab_unfetched":
        return "missing page"
    if report.status in (CodalReport.Status.BLOCKED_NETWORK, CodalReport.Status.BLOCKED_STORAGE):
        return "missing page"
    return report.error_code or f"not proven ({report.status})"


def _months(period_start, period_end):
    if not is_jalali(period_start) or not is_jalali(period_end):
        return None
    (y1, m1), (y2, m2) = (map(int, day.split("-")[:2]) for day in (period_start, period_end))
    return (y2 - y1) * 12 + m2 - m1 + 1


def _shown(kind, report):
    """The stock page's own reading of this filing: `(point, {code: million Rial})`."""
    period = report.period_end
    if kind == "monthly_sales":
        view = explore_api._monthly_sales(None, period, period, latest={period: report})
    else:
        read = explore_api._income_statements if kind == "income" else explore_api._balance_sheets
        view = read(None, period, period, latest={(period, report.is_consolidated): report})
    if not view["points"]:
        return None, {}
    point = view["points"][0]
    if kind == "balance":
        texts = {f"balance.{name}": text for name, text in point["values"].items()}
    elif kind == "income":
        texts = {"income.operating_revenue": point["revenue"], "income.net_profit": point["net_profit"]}
    else:
        texts = {"sales.revenue": point["value"]}
    return point, {code: number(text) for code, text in texts.items()}


class Command(BaseCommand):
    help = "Read-only: grade a random sample of the Codal figures we show against the saved originals."

    def add_arguments(self, parser):
        parser.add_argument("--per", type=int, default=20,
                            help="Statements per statement type and period length (default 20).")
        parser.add_argument("--seed", default="1", help="Same seed, same sample.")
        parser.add_argument("--since", default="", help="Only periods ending on or after this Jalali date.")
        parser.add_argument("--until", default="", help="Only periods ending on or before this Jalali date.")
        parser.add_argument("--max-seconds", type=int, default=55, help="Stop and print after this long.")
        parser.add_argument("--query-timeout-ms", type=int, default=5000)

    def handle(self, *args, **options):
        for name in ("per", "max_seconds", "query_timeout_ms"):
            if options[name] < 1:
                raise CommandError(f"--{name.replace('_', '-')} must be at least 1")
        for name in ("since", "until"):
            if options[name] and not is_jalali(options[name]):
                raise CommandError(f"--{name} must be a Jalali date such as 1404-12-29")
        self.options = options
        self.looked_at = Counter()                   # category
        self.withheld = defaultdict(Counter)         # kind -> reason
        self.statements = defaultdict(Counter)       # (kind, months) -> outcome
        self.figures = defaultdict(Counter)          # (kind, months) -> outcome
        self.causes = defaultdict(Counter)           # kind -> (outcome, cause)
        self.sums = defaultdict(Counter)             # (kind, check) -> passed
        self.repeats = defaultdict(Counter)          # kind -> outcome
        self.examples = defaultdict(list)
        self.latest = {}                             # (category, symbol) -> report ids on the page
        self.scale_checked = Counter()               # kind
        self.sampling_cut = False
        self.slow = 0
        self.stage = "choosing the sample"
        started, stopped = time.monotonic(), ""
        # A rare period length must not eat the time meant for checking.
        self.sample_until = started + options["max_seconds"] * 0.4
        with _read_only(options["query_timeout_ms"]):
            try:
                with _time_limit(options["max_seconds"]):
                    self._run()
            except _OutOfTime:
                stopped = f"time limit reached while {self.stage}"
            except OperationalError as exc:
                stopped = f"database too slow or unavailable while {self.stage} ({type(exc).__name__})"
        self._print(time.monotonic() - started, stopped)

    # -------------------------------------------------------------- the sample

    def _run(self):
        strata = {}
        # Monthly sales first: one group, quickly filled.
        for category, kinds in reversed(_KINDS.items()):
            strata |= self._sample(category, kinds)
        # One from each group in turn, so a run cut short is thin everywhere
        # instead of missing whole groups.
        self.stage = "checking statements"
        for turn in zip_longest(*strata.values()):
            for item in filter(None, turn):
                self._patiently(self._check, *item)

    def _patiently(self, step, *args):
        """Skip a query that hit its time limit; give up when that keeps happening."""
        try:
            return step(*args)
        except OperationalError:
            self.slow += 1
            if self.slow >= _MAX_SLOW_QUERIES or not connection.is_usable():
                raise
            return None

    def _sample(self, category, kinds):
        """{(kind, months): [(kind, months, report)]} of filings the page shows."""
        per = self.options["per"]
        reports = CodalReport.objects.filter(category=category).exclude(period_end="")
        if self.options["since"]:
            reports = reports.filter(period_end__gte=self.options["since"])
        if self.options["until"]:
            reports = reports.filter(period_end__lte=self.options["until"])
        # Ordering by a hash of the id and the seed is random, repeatable, and
        # barely moves when new filings arrive.
        ids = list(reports.annotate(draw=MD5(Concat(
            Value(f"{self.options['seed']}:"), Cast(F("pk"), CharField()), output_field=TextField(),
        ))).order_by("draw").values_list("pk", flat=True)[:per * _SCAN_FACTOR])
        strata = {(kind, months): [] for kind, spans in kinds.items() for months in spans}
        for at in range(0, len(ids), _BATCH):
            if all(len(chosen) >= per for chosen in strata.values()):
                break
            if time.monotonic() > self.sample_until:
                self.sampling_cut = True
                break
            self._patiently(self._sample_batch, category, kinds, ids[at:at + _BATCH], strata)
        return strata

    def _sample_batch(self, category, kinds, ids, strata):
        reports = CodalReport.objects.select_related("announcement").in_bulk(ids)
        codes = {_ANCHORS[kind]: kind for kind in kinds}
        months = {}
        for report_id, code, dimensions in CodalCandidateFact.objects.filter(
            extraction__report_id__in=ids, extraction__parser_version__in=_versions(category),
            verification_status=CodalVerification.RECONCILED, fact_code__in=codes,
        ).values_list("extraction__report_id", "fact_code", "dimensions"):
            months[report_id, codes[code]] = 1 if code == "sales.revenue" else (
                dimensions.get("period_months") or dimensions.get("reporting_months"))
        for pk in ids:
            report = reports.get(pk)
            if report is None:
                continue
            self.looked_at[category] += 1
            for kind in kinds:
                group = strata.get((kind, months.get((pk, kind))))
                if (pk, kind) not in months:
                    self.withheld[kind][_withheld(report)] += 1
                elif group is None:
                    self.withheld[kind]["unusual period length"] += 1
                elif len(group) < self.options["per"]:
                    if self._on_page(category, report):
                        group.append((kind, months[pk, kind], report))
                    else:
                        self.withheld[kind]["replaced by a newer filing"] += 1

    def _on_page(self, category, report):
        """Whether the page's own rule picks this filing for its period.

        That rule works from announcements, so a newer correction nobody has read
        yet also takes the older figures off the page.
        """
        symbol = report.announcement.symbol
        if (category, symbol) not in self.latest:
            pick = (explore_api._latest_monthly_reports if category == _Category.PRODUCTION_SALES
                    else explore_api._latest_statement_reports)
            self.latest[category, symbol] = {
                chosen.pk for chosen in pick(symbol, "", "9999").values() if chosen}
        return report.pk in self.latest[category, symbol]

    # ----------------------------------------------------------- one statement

    def _check(self, kind, months, report):
        point, shown = _shown(kind, report)
        if not shown:
            self.withheld[kind]["held back by the page's own rules"] += 1
            return
        consolidated = None if kind == "monthly_sales" else report.is_consolidated
        page, problem = self._original(kind, point["artifact_id"], consolidated)
        if problem:
            graded = {code: (UNCONFIRMED, problem) for code in shown}
        else:
            graded = grade(
                page, shown, period_end=report.period_end, consolidated=consolidated,
                # A balance sheet is a single day; only a flow has a length to get wrong.
                months=None if kind == "balance" else _months(point["period_start_jalali"], report.period_end),
            )
        outcomes = Counter(outcome for outcome, _ in graded.values())
        self.figures[kind, months].update(outcomes)
        self.statements[kind, months][
            WRONG if outcomes[WRONG] else UNCONFIRMED if outcomes[UNCONFIRMED] else RIGHT] += 1
        for outcome, cause in graded.values():
            if outcome != RIGHT:
                self.causes[kind][outcome, cause] += 1
                self._example((kind, cause), report)
        if problem:
            return
        self.scale_checked[kind] += page.scale_checked
        for check, passed in sums(page, kind, shown, report.period_end).items():
            self.sums[kind, check][passed] += 1
            if not passed:
                self._example((kind, check), report)
        self._compare_filings(kind, report, page, shown)

    def _original(self, kind, artifact_id, consolidated):
        artifact = CodalArtifact.objects.get(pk=artifact_id)
        if artifact.size_bytes > _MAX_BYTES:
            return None, "original too large to read here"
        try:
            content = load_artifact(artifact)
        except CodalBlockedStorage as exc:
            return None, f"missing page: saved original not readable ({exc})"
        if is_origin_notice(content):
            return None, "missing page: a Codal notice was saved instead"
        return read_page(content, kind, consolidated), ""

    def _compare_filings(self, kind, report, page, shown):
        """The same period as other filings of this company state it."""
        ours = {report.period_end: (shown, False)}
        if kind != "monthly_sales":
            for period in page.periods:
                if period.date != report.period_end:
                    amounts = {code: page.amount(period, code) for code in shown}
                    # Printed twice, plain and restated: the plain one is the claim.
                    if period.date not in ours or not period.restated:
                        ours[period.date] = (amounts, period.restated)
        others = defaultdict(lambda: defaultdict(list))
        for fact in CodalCandidateFact.objects.filter(
            extraction__report__announcement__symbol=report.announcement.symbol,
            extraction__report__category=report.category,
            extraction__report__is_consolidated=report.is_consolidated,
            extraction__report__period_end__in=list(ours),
            extraction__parser_version__in=_versions(report.category),
            verification_status=CodalVerification.RECONCILED, fact_code__in=list(shown),
            unit__in=list(explore_api._TO_MILLION_RIAL),
        ).exclude(extraction__report=report).select_related("extraction__report"):
            others[fact.extraction.report][fact.extraction_id].append(fact)
        for other, readings in others.items():
            if kind == "monthly_sales":
                current = readings.values()
            else:  # an older reader's figures count only while the page still uses them
                current = explore_api._current_readings(other, readings)
            theirs = {fact.fact_code: number(explore_api._million_rial(fact))
                      for facts in current for fact in facts}
            amounts, restated = ours[other.period_end]
            differences = {
                difference(amounts[code], amount) for code, amount in theirs.items()
                # One filing may round to thousands of Rial and the other to millions.
                if amounts.get(code) is not None and abs(amounts[code] - amount) > 1
            }
            if not any(amounts.get(code) is not None for code in theirs):
                continue
            if not differences:
                outcome = "same"
            elif differences & {"scale", "sign"}:
                # Restating a period never multiplies it by 1,000 or flips it.
                outcome = "differ by " + " and ".join(sorted(differences & {"scale", "sign"}))
            elif (restated or report.is_correction or other.is_correction
                  or report.is_audited is not other.is_audited):
                outcome = "differ, restated or audited since"
            else:
                outcome = "differ, no restatement stated"
            self.repeats[kind][outcome] += 1
            if outcome not in ("same", "differ, restated or audited since"):
                self._example((kind, outcome), report, other)

    def _example(self, key, *reports):
        label = "/".join(str(report.pk) for report in reports)
        if label not in self.examples[key] and len(self.examples[key]) < _EXAMPLES:
            self.examples[key].append(label)

    # -------------------------------------------------------------- the answer

    def _print(self, seconds, stopped):
        out = self.stdout.write
        options = self.options
        out(f"Codal figures check: seed={options['seed']} per={options['per']} "
            f"since={options['since'] or '-'} until={options['until'] or '-'} "
            f"took {seconds:.0f}s, wrote nothing")
        if stopped:
            out(f"STOPPED EARLY: {stopped}. The counts below cover only what was reached.")
        if self.sampling_cut:
            out("Sampling used its share of the time, so some groups are smaller than asked.")
        if self.slow:
            out(f"Skipped {self.slow} queries that passed {options['query_timeout_ms']} ms.")
        for category, kinds in _KINDS.items():
            for kind, spans in kinds.items():
                self._print_kind(out, kind, spans, self.looked_at[category])

    def _print_kind(self, out, kind, spans, looked_at):
        out(f"\n== {kind} ==")
        for months in spans:
            statements, figures = self.statements[kind, months], self.figures[kind, months]
            decided = statements[RIGHT] + statements[WRONG]
            line = (f"{months:>2} months: {sum(statements.values())} statements: "
                    f"{statements[RIGHT]} right, {statements[WRONG]} wrong, {statements[UNCONFIRMED]} not confirmed"
                    f" | figures: {figures[RIGHT]} right, {figures[WRONG]} wrong, "
                    f"{figures[UNCONFIRMED]} not confirmed")
            if decided:
                line += (f" | of the {decided} that could be checked, at least "
                         f"{_floor(statements[RIGHT], decided):.0%} right (95% sure)")
            out(line)
        for (outcome, cause), count in self.causes[kind].most_common():
            out(f"  {outcome}: {cause}: {count} figures{self._ids(kind, cause)}")
        if kind != "monthly_sales":
            out(f"  unit also matched the registered capital printed on the page: "
                f"{self.scale_checked[kind]} statements; the rest rely on the printed unit alone")
        for (of, check), results in self.sums.items():
            if of == kind:
                out(f"  sum: {check}: {results[True]} pass, {results[False]} fail{self._ids(kind, check)}")
        for outcome, count in self.repeats[kind].most_common():
            out(f"  same period in two filings: {outcome}: {count}{self._ids(kind, outcome)}")
        hidden = self.withheld[kind]
        if hidden:
            out(f"  not on screen, of {looked_at} filings looked at: "
                + ", ".join(f"{reason} {count}" for reason, count in hidden.most_common(8)))

    def _ids(self, *key):
        return f" (reports {', '.join(self.examples[key])})" if self.examples[key] else ""


def _floor(right, total):
    """Lower end of the 95% Wilson interval: 50 of 50 right proves 93%, not 100%."""
    z = 1.96
    share = right / total
    centre = share + z * z / (2 * total)
    spread = z * sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    return (centre - spread) / (1 + z * z / total)
