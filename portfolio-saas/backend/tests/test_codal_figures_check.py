"""`check_codal_figures` must tell a right figure from each way one can be wrong."""

import hashlib
import json
import re
import time
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.db.models import F

from marketdata.codal_accuracy import RIGHT, UNCONFIRMED, WRONG, difference, grade, read_page, sums
from marketdata.codal_parsers import ParsedDocument, extract_typed_facts, parse_html
from marketdata.codal_pipeline import _persist_parsed
from marketdata.codal_statements import parse_statement
from marketdata.codal_storage import CodalBlockedStorage
from marketdata.management.commands import check_codal_figures
from marketdata.models import (
    CodalAnnouncement, CodalArtifact, CodalCandidateFact, CodalReport,
)

FIXTURES = Path(__file__).parent / "fixtures" / "codal"
SALES = (FIXTURES / "monthly_sales_merged_headers.html").read_bytes()
UNIT = "کلیه مبالغ به میلیون ریال است"
THOUSANDS = "کلیه مبالغ به هزار ریال است"
END, PRIOR = "1404/12/29", "1403/12/30"

INCOME = {
    "درآمدهای عملیاتی": (1000, 800),
    "بهای تمام شده درآمدهای عملیاتی": (-600, -500),
    "سود(زیان) ناخالص": (400, 300),
    "هزینه های فروش، اداری و عمومی": (-100, -90),
    "سایر درآمدها": (20, 10),
    "سود(زیان) عملیاتی": (320, 220),
    "سود(زیان) خالص عملیات در حال تداوم": (250, 170),
    "سود (زیان) خالص عملیات متوقف شده": (0, 0),
    "سود(زیان) خالص": (250, 170),
    "سود (زیان) خالص هر سهم – ریال": (500, 340),
    "سرمایه": (500, 500),
}
BALANCE = {
    "دارایی های غیرجاری": (None, None),
    "دارایی های ثابت مشهود": (300, 250),
    "سایر دارایی ها": (100, 50),
    "جمع دارایی های غیرجاری": (400, 300),
    "دارایی های جاری": (None, None),
    "موجودی مواد و کالا": (450, 400),
    "موجودی نقد": (150, 100),
    "جمع دارایی های جاری": (600, 500),
    "جمع دارایی ها": (1000, 800),
    "حقوق مالکانه": (None, None),
    "سرمایه": (500, 500),
    "سود (زیان) انباشته": (200, 100),
    "جمع حقوق مالکانه": (700, 600),
    "جمع بدهی های غیرجاری": (100, 50),
    "جمع بدهی های جاری": (200, 150),
    "جمع بدهی ها": (300, 200),
    "جمع حقوق مالکانه و بدهی ها": (1000, 800),
}


def page(kind="income", rows=None, *, unit=UNIT, end=END, prior=PRIOR, prior_heading="دوره منتهی به",
         registered="500", printed_end=None):
    """A small Codal statement page: one sheet, this period and the one before."""
    cells = [{"address": "A1", "columnCode": 1, "cellGroupName": "Header", "value": "شرح"}]
    for letter, code, heading, date in (
        ("B", 2, "دوره منتهی به", end), ("C", 3, prior_heading, prior),
    ):
        printed = printed_end if printed_end and letter == "B" else date
        cells.append({"address": f"{letter}1", "columnCode": code, "cellGroupName": "Header",
                      "value": f"{heading} {printed}", "periodEndToDate": date})
    for row, (label, figures) in enumerate((rows or (INCOME if kind == "income" else BALANCE)).items(), 2):
        for letter, code, value, date in (("A", 1, label, ""), ("B", 2, figures[0], end), ("C", 3, figures[1], prior)):
            cells.append({"address": f"{letter}{row}", "columnCode": code, "cellGroupName": "Body", "rowCode": row,
                          "value": "" if value is None else str(value), "periodEndToDate": date})
    source = {
        "title_En": "FinancialStatement-Listed-Product-V9", "period": 12, "periodEndToDate": end,
        "yearEndToDate": end, "isConsolidated": False, "isAudited": False,
        "sheets": [{"code": 1, "title_Fa": "صورت سود و زیان" if kind == "income" else "صورت وضعیت مالی",
                    "tables": [{"metaTableId": 1, "description": unit, "cells": cells}]}],
    }
    return (
        '<html><body><span id="ctl00_txbCompanyName">شرکت نمونه</span><span id="ctl00_txbSymbol">نمونه</span>'
        f'<span id="ctl00_lblPeriod">12 ماهه</span><span id="ctl00_lblListedCapital">{registered}</span>'
        f'<script>var datasource = {json.dumps(source, ensure_ascii=False)};</script></body></html>'
    ).encode()


@pytest.fixture
def archive(monkeypatch):
    """Saved originals by artifact id; an exception stands for an unreadable one."""
    pages = {}

    def load(artifact):
        content = pages[artifact.pk]
        if isinstance(content, Exception):
            raise content
        return content

    monkeypatch.setattr(check_codal_figures, "load_artifact", load)
    # Nothing here may reach Codal, whatever path the command takes.
    monkeypatch.setattr("requests.Session.get", lambda *a, **k: pytest.fail("contacted the network"))
    return pages


def file_statement(archive, content, *, period="1404-12-29", published="1405-02-01", correction=False):
    """Store one filing through the real extractor, exactly as production does."""
    number = CodalAnnouncement.objects.count()
    announcement = CodalAnnouncement.objects.create(
        symbol="نمونه", company_name="شرکت نمونه", code=f"f{number}",
        title=f"صورت های مالی دوره منتهی به {period} (حسابرسی نشده)",
        date_publish=published, link=f"https://codal.ir/Reports/Decision.aspx?LetterSerial={number}",
    )
    report = CodalReport.objects.create(
        announcement=announcement, category=CodalAnnouncement.Category.STATEMENTS, period_end=period,
        is_audited=False, is_correction=correction, status=CodalReport.Status.PARSED,
        parser_version=settings.CODAL_STATEMENT_PARSER_VERSION,
    )
    facts = parse_statement(content, symbol="نمونه", company_name="شرکت نمونه", title="صورت های مالی",
                            period_end=period, is_consolidated=False, is_audited=False)
    assert {fact["verification_status"] for fact in facts} == {"reconciled"}
    _store(archive, report, content, facts)
    return report


def _store(archive, report, content, facts):
    checksum = hashlib.sha256(content).hexdigest()
    artifact = CodalArtifact.objects.create(
        report=report, kind=CodalArtifact.Kind.HTML, source_url=f"{report.announcement.link}&n={len(archive)}",
        checksum_sha256=checksum, s3_key="k", fetch_status=CodalArtifact.FetchStatus.STORED,
    )
    archive[artifact.pk] = content
    _persist_parsed(report, artifact, ParsedDocument(facts=facts))


def run(**options):
    out = StringIO()
    call_command("check_codal_figures", stdout=out, **{"per": 5, **options})
    return out.getvalue()


def facts_of(report):
    return CodalCandidateFact.objects.filter(extraction__report=report)


# ------------------------------------------------------------- the second reader

REAL = [
    ("foolad_interim_income_v9", "فولاد", "فولاد مبارکه اصفهان", "1405-03-31", False),
    ("foolad_interim_balance_v9", "فولاد", "فولاد مبارکه اصفهان", "1405-03-31", False),
    ("foolad_annual_consolidated_income_v9", "فولاد", "فولاد مبارکه اصفهان", "1404-12-29", True),
    ("foolad_annual_consolidated_balance_v9", "فولاد", "فولاد مبارکه اصفهان", "1404-12-29", True),
    ("otc_standalone_income_v9", "بجهرم", "توسعه مولد نیروگاهی جهرم", "1404-12-29", False),
    ("registered_consolidated_balance_v9", "دحاوی", "الحاوی", "1404-12-29", True),
    ("registered_standalone_late_charset_v9", "کهرام", "تولیدی گرانیت بهسرام", "1404-12-29", False),
    ("repeated_cell_balance_v8", "وساخت", "سرمایه گذاری ساختمان ایران", "1405-06-31", True),
    ("insurer_two_sided_balance_v8", "بخاور", "بیمه زندگی خاورمیانه", "1405-06-31", False),
    ("insurer_income_v8", "بخاور", "بیمه زندگی خاورمیانه", "1405-06-31", False),
    ("investment_income_v8", "سفارس", "سیمان فارس و خوزستان", "1403-05-31", False),
    ("investment_two_sided_balance_v8", "وشمال", "سرمایه گذاری چشم انداز توسعه شمال", "1403-06-31", False),
]


@pytest.mark.parametrize("name,symbol,company,period,consolidated", REAL)
def test_both_readers_agree_on_real_saved_pages(name, symbol, company, period, consolidated):
    content = (FIXTURES / f"{name}.html").read_bytes()
    kind = "balance" if "balance" in name else "income"
    facts = parse_statement(content, symbol=symbol, company_name=company, title="صورت های مالی",
                            period_end=period, is_consolidated=consolidated, is_audited=False)
    codes = {"income.operating_revenue", "income.net_profit"} if kind == "income" else None
    shown = {f["fact_code"]: f["numeric_value"] for f in facts if codes is None or f["fact_code"] in codes}
    second = read_page(content, kind)
    graded = grade(second, shown, period_end=period, consolidated=consolidated)
    assert shown and set(graded.values()) == {(RIGHT, "")}
    checks = sums(second, kind, shown, period)
    assert checks and all(checks.values())


def test_a_wrong_figure_is_named_by_its_cause():
    second = read_page(page(), "income")

    def cause(net_profit, **about):
        return grade(second, {"income.net_profit": Decimal(net_profit)},
                     **{"period_end": "1404-12-29", "consolidated": False, **about})["income.net_profit"]

    assert cause(250) == (RIGHT, "")
    assert cause(-250) == (WRONG, "sign")
    assert cause("0.25") == (WRONG, "scale")
    assert cause(170) == (WRONG, "period")  # last year's column
    assert cause(251) == (WRONG, "value")
    assert cause(250, consolidated=True) == (WRONG, "consolidated or parent-only")
    assert cause(250, period_end="1403-06-31") == (WRONG, "period")
    assert cause(250, months=6) == (WRONG, "period")


def test_the_printed_date_is_read_not_the_hidden_one():
    # The extractor trusts `periodEndToDate`; a page that prints another date is caught.
    second = read_page(page(printed_end="1404/09/30"), "income")
    assert grade(second, {"income.net_profit": Decimal(250)}, period_end="1404-12-29",
                 )["income.net_profit"] == (WRONG, "period")


def test_a_unit_the_registered_capital_contradicts_is_not_called_right():
    shown = {"income.net_profit": Decimal("0.25")}
    second = read_page(page(unit=THOUSANDS), "income")
    outcome, cause = grade(second, shown, period_end="1404-12-29")["income.net_profit"]
    assert outcome == UNCONFIRMED and "registered capital" in cause
    # Really filed in thousands: the capital line is a thousand times larger too.
    honest = read_page(page(unit=THOUSANDS, registered="0.5"), "income")
    assert grade(honest, shown, period_end="1404-12-29")["income.net_profit"] == (RIGHT, "")


@pytest.mark.parametrize("unit", ["کلیه مبالغ به میلیارد ریال است", "کلیه مبالغ به هزار تومان است"])
def test_a_unit_this_reader_does_not_convert_confirms_nothing(unit):
    second = read_page(page(unit=unit), "income")
    assert grade(second, {"income.net_profit": Decimal(250)}, period_end="1404-12-29",
                 )["income.net_profit"] == (UNCONFIRMED, "unit not stated in Rial")


def test_the_sheet_of_the_wanted_scope_is_read():
    both = page().decode()
    start = both.index("var datasource = ") + len("var datasource = ")
    source, end = json.JSONDecoder().raw_decode(both, start)
    group = json.loads(json.dumps(source["sheets"][0]).replace('"250"', '"999"'))
    group["title_Fa"] = "صورت سود و زیان تلفیقی"
    source["sheets"].insert(0, group)
    content = (both[:start] + json.dumps(source, ensure_ascii=False) + both[end:]).encode()
    for consolidated, profit in ((False, 250), (True, 999)):
        second = read_page(content, "income", consolidated)
        assert grade(second, {"income.net_profit": Decimal(profit)}, period_end="1404-12-29",
                     consolidated=consolidated)["income.net_profit"] == (RIGHT, "")


def test_a_current_column_without_a_printed_date_is_not_called_wrong():
    second = read_page(page(printed_end="جاری"), "income")
    assert grade(second, {"income.net_profit": Decimal(250)}, period_end="1404-12-29",
                 )["income.net_profit"] == (UNCONFIRMED, "a column with no printed period")


def test_the_unit_note_is_read_as_a_person_sees_it():
    def scale(note, unit=""):
        content = page(unit=unit).decode().replace("<script>", f'<p id="ctl00_pPriceNote">{note}</p><script>')
        return read_page(content.encode(), "income").scale

    assert scale("مبالغ به میلیون&nbsp;ریال") == 1
    # The table's own foreign unit is never overruled by the page's Rial note.
    assert scale("مبالغ به میلیون ریال", unit="ارقام به هزار دلار") is None


def test_a_scale_difference_survives_rounding():
    assert difference(Decimal(1234567), Decimal(1235)) == "scale"
    assert difference(Decimal(2000), Decimal(1)) == "value"
    assert difference(Decimal(1000), Decimal(800)) == "value"


def test_detail_lines_that_miss_their_subtotal_are_reported():
    second = read_page(page("balance", {**BALANCE, "سایر دارایی ها": (90, 50)}), "balance")
    checks = sums(second, "balance", {"balance.total_assets": Decimal(1000)}, "1404-12-29")
    assert checks["detail lines add up to their subtotals"] is False
    assert checks["assets = liabilities + equity"] is True


def test_a_page_that_is_not_a_statement_is_not_confirmed():
    for content in (b"", b"%PDF-1.7", b"PK\x03\x04", b"<html>var datasource = {bad</html>", page("balance")):
        assert read_page(content, "income").problem


# ------------------------------------------------------------------ the command

@pytest.mark.django_db
def test_right_statements_are_counted_right(archive):
    file_statement(archive, page())
    # A later filing of the same period takes the earlier one off the page.
    file_statement(archive, page("balance"), published="1405-02-02")
    text = run()
    income, balance = text.split("== income ==")[1].split("== balance ==")
    assert "replaced by a newer filing 1" in income
    assert "12 months: 1 statements: 1 right, 0 wrong, 0 not confirmed" in balance
    assert "wrong:" not in text and "0 fail" in text and re.search(r"[1-9]\d* fail", text) is None


@pytest.mark.django_db
def test_a_filing_the_page_hides_is_not_graded(archive):
    file_statement(archive, page())
    # A correction nobody has read yet: no report, but the page already drops the old figures.
    CodalAnnouncement.objects.create(
        symbol="نمونه", title="اصلاحیه صورت های مالی سال مالی منتهی به 1404/12/29 (حسابرسی نشده)",
        code="new", date_publish="1405-03-01")
    text = run()
    assert "replaced by a newer filing 1" in text and " 1 right" not in text


@pytest.mark.django_db
def test_figures_that_could_not_be_checked_stay_out_of_the_headline(archive):
    report = file_statement(archive, page())
    archive[CodalArtifact.objects.get(report=report).pk] = CodalBlockedStorage("NoSuchKey")
    assert "that could be checked" not in run()


@pytest.mark.django_db
def test_a_wrong_scale_is_found(archive):
    report = file_statement(archive, page("balance"))
    facts_of(report).update(unit="thousand_rial")
    text = run()
    assert "12 months: 1 statements: 0 right, 1 wrong" in text
    assert re.search(rf"wrong: scale: \d+ figures \(reports {report.pk}\)", text)  # named once


@pytest.mark.django_db
def test_a_wrong_sign_is_found(archive):
    report = file_statement(archive, page())
    # Both profit lines flipped: the extractor's own sum still holds.
    facts_of(report).filter(fact_code__in=["income.net_profit", "income.continuing_profit"]).update(
        numeric_value=-F("numeric_value"))
    text = run()
    assert f"wrong: sign: 1 figures (reports {report.pk})" in text
    assert f"profit per share has the sign of net profit: 0 pass, 1 fail (reports {report.pk})" in text


@pytest.mark.django_db
def test_missing_pages_are_counted_not_guessed(archive):
    lost = file_statement(archive, page())
    archive[CodalArtifact.objects.get(report=lost).pk] = CodalBlockedStorage("NoSuchKey")
    CodalReport.objects.filter(pk=lost.pk).update(
        status=CodalReport.Status.BLOCKED_NETWORK, error_code="statement_tab_unfetched")
    text = run()
    income, balance = text.split("== income ==")[1].split("== balance ==")
    assert "0 right, 0 wrong, 1 not confirmed" in income
    assert "missing page: saved original not readable (NoSuchKey)" in income
    assert "of 1 filings looked at: missing page 1" in balance


@pytest.mark.django_db
def test_a_restated_period_is_not_called_a_mismatch(archive):
    earlier = file_statement(archive, page(end=PRIOR, prior="1402/12/29", rows={
        label: (figures[1], figures[1]) for label, figures in INCOME.items()
    }), period="1403-12-30", published="1404-02-01")
    changed = {**INCOME, "درآمدهای عملیاتی": (1000, 810)}
    file_statement(archive, page(rows=changed, prior_heading="تجدید ارائه شده دوره منتهی به"))
    text = run()
    assert "same period in two filings: differ, restated or audited since: 1" in text

    # The same change without the word "restated" anywhere is a real question.
    other = file_statement(archive, page(rows=changed), published="1405-03-01")
    text = run()
    assert f"differ, no restatement stated: 1 (reports {other.pk}/{earlier.pk})" in text


@pytest.mark.django_db
def test_a_period_stored_at_another_scale_is_never_a_restatement(archive):
    earlier = file_statement(archive, page(end=PRIOR, prior="1402/12/29", rows={
        label: (figures[1], figures[1]) for label, figures in INCOME.items()
    }), period="1403-12-30", published="1404-02-01")
    facts_of(earlier).update(unit="thousand_rial")
    file_statement(archive, page(prior_heading="تجدید ارائه شده دوره منتهی به"))
    assert "same period in two filings: differ by scale: 1" in run()


@pytest.mark.django_db
def test_monthly_sales_are_checked_against_their_own_table(archive):
    announcement = CodalAnnouncement.objects.create(
        symbol="نمونه", title="گزارش فعالیت ماهانه", code="m1", date_publish="1405-04-05",
        link="https://codal.ir/Reports/Decision.aspx?LetterSerial=m1")
    report = CodalReport.objects.create(
        announcement=announcement, category=CodalAnnouncement.Category.PRODUCTION_SALES,
        period_end="1405-03-31", parser_version=settings.CODAL_PARSER_VERSION, status=CodalReport.Status.PARSED)
    _store(archive, report, SALES, extract_typed_facts(parse_html(SALES), 3, "1405-03-31").facts)
    text = run()
    assert "1 months: 1 statements: 1 right, 0 wrong, 0 not confirmed" in text
    assert "returns - discounts: 1 pass, 0 fail" in text

    facts_of(report).filter(verification_status="reconciled").update(numeric_value=F("numeric_value") * 1000)
    assert f"wrong: scale: 1 figures (reports {report.pk})" in run()


@pytest.mark.django_db
def test_a_month_of_zero_sales_is_zero_and_not_missing(archive):
    content = re.sub("<td>[۰-۹,]+</td>", "<td>۰</td>", SALES.decode()).encode()
    announcement = CodalAnnouncement.objects.create(
        symbol="نمونه", title="گزارش فعالیت ماهانه", code="m0", date_publish="1405-04-05",
        link="https://codal.ir/Reports/Decision.aspx?LetterSerial=m0")
    report = CodalReport.objects.create(
        announcement=announcement, category=CodalAnnouncement.Category.PRODUCTION_SALES,
        period_end="1405-03-31", parser_version=settings.CODAL_PARSER_VERSION, status=CodalReport.Status.PARSED)
    _store(archive, report, content, extract_typed_facts(parse_html(content), 3, "1405-03-31").facts)

    point, shown = check_codal_figures._shown("monthly_sales", report)
    assert point["value"] == "0.000000000000"  # not "0E-12", which reads as no number
    assert shown == {"sales.revenue": 0}
    text = run()
    assert "1 months: 1 statements: 1 right, 0 wrong, 0 not confirmed" in text
    assert "returns - discounts: 1 pass, 0 fail" in text

    facts_of(report).filter(verification_status="reconciled").update(numeric_value=None)
    assert check_codal_figures._shown("monthly_sales", report) == (None, {})


@pytest.mark.django_db
def test_a_seed_repeats_its_sample(archive, monkeypatch):
    for month in range(1, 13):
        report = file_statement(archive, page(), published=f"1405-{month:02d}-01")
        CodalAnnouncement.objects.filter(pk=report.announcement_id).update(symbol=f"نمونه{month}")
    drawn = []
    monkeypatch.setattr(check_codal_figures.Command, "_check", lambda self, *item: drawn.append(item[2].pk))

    def draw(seed):
        drawn.clear()
        run(per=4, seed=seed)
        return list(drawn)

    first = draw("1")
    assert len(first) == 4 and draw("1") == first
    assert any(draw(str(seed)) != first for seed in range(2, 6))


@pytest.mark.django_db(transaction=True)
def test_the_session_cannot_write_and_is_handed_back(archive):
    report = file_statement(archive, page())
    before = list(facts_of(report).values())
    with check_codal_figures._read_only(1000):
        with pytest.raises(DatabaseError, match="read-only"):
            facts_of(report).update(unit="rial")
    run()
    assert list(facts_of(report).values()) == before
    assert facts_of(report).update(unit="rial")  # writable again


@pytest.mark.django_db(transaction=True)
def test_the_run_stops_itself_and_still_reports(archive, monkeypatch):
    file_statement(archive, page())

    def slow(self, *item):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(20)")

    monkeypatch.setattr(check_codal_figures.Command, "_check", slow)
    started = time.monotonic()
    text = run(max_seconds=1, query_timeout_ms=30000)
    assert time.monotonic() - started < 10
    assert "STOPPED EARLY: time limit reached while checking statements" in text
    assert CodalReport.objects.count() == 1  # the connection still works


@pytest.mark.django_db(transaction=True)
def test_a_slow_query_is_skipped_and_said_so(archive, monkeypatch):
    file_statement(archive, page())

    def slow(self, *item):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(20)")

    monkeypatch.setattr(check_codal_figures.Command, "_check", slow)
    assert "Skipped 1 queries that passed 200 ms" in run(query_timeout_ms=200)
