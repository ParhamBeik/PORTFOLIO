"""A second, separate reading of a saved Codal page, to grade the figures we show.

Nothing here imports the extractor (`codal_parsers`, `codal_statements`): a
shared helper would repeat its mistake and call it agreement. Where the two could
use the same evidence, this one uses what a person reads on the page:

* the period comes from the date PRINTED in the column heading, where the
  extractor uses the cell's hidden `periodEndToDate`;
* the label of a figure is the nearest text to its left, where the extractor
  works out label columns from the headings;
* the scope comes from the sheet's own printed title;
* the scale comes from the printed unit, and is then doubted if the sheet's
  capital line is a thousand times off the registered capital printed above it.

Both readings start from the same saved page, so a figure the company itself
filed wrongly is outside what this can see; the sums below are the only hint.
Every amount is in million Rial, the unit the site shows.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html import unescape
from html.parser import HTMLParser

RIGHT, WRONG, UNCONFIRMED = "right", "wrong", "not confirmed"

_DATE = re.compile(r"(1[34]\d\d)[/-](\d{1,2})[/-](\d{1,2})")
_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_LETTER = re.compile(r"[^\W\d_]")
_THOUSANDS = tuple(Decimal(10) ** power for power in (3, 6, 9))

# Folded labels (letters only), as whole-label patterns.
_LABELS = {
    "income": {
        "income.operating_revenue": "(جمع)?درآمدهایعملیاتی|درآمدهایبیمهای",
        "income.cost_of_revenue": "بهایتمامشدهدرآمدهایعملیاتی",
        "income.gross_profit": "(سودزیان|سود|زیان)ناخالص(فعالیتهایبیمهای)?",
        "income.operating_profit": "(سودزیان|سود|زیان)عملیاتی",
        "income.continuing_profit": "(سودزیان|سود|زیان)خالصعملیاتدرحالتداوم",
        "income.discontinued_profit":
            "(سودزیان|سود|زیان)(خالص)?عملیاتمتوقفشده(پسازاثرمالیاتی)?",
        "income.net_profit": "(سودزیان|سود|زیان)خالص",
        "eps": "(سودزیان|سود|زیان)خالصهرسهمریال",
    },
    "balance": {
        "balance.cash": "موجودینقد",
        "balance.current_assets": "جمعداراییهایجاری",
        "balance.noncurrent_assets": "جمعداراییهایغیرجاری",
        "balance.total_assets": "جمعداراییها",
        "balance.current_liabilities": "جمعبدهیهایجاری",
        "balance.noncurrent_liabilities": "جمعبدهیهایغیرجاری",
        "balance.total_liabilities": "جمعبدهیها",
        "balance.total_equity": "جمعحقوق(مالکانه|صاحبانسهام)",
        "balance.short_term_borrowings": "تسهیلاتمالی",
        "balance.long_term_borrowings": "تسهیلاتمالیبلندمدت",
        "balance.liabilities_and_equity":
            "جمعحقوق(مالکانه|صاحبانسهام)وبدهیها|جمعبدهیهاوحقوق(مالکانه|صاحبانسهام)",
    },
}
_FOREIGN = ("تومان", "دلار", "یورو", "درهم", "دینار", "پوند", "یوان", "روبل", "لیر",
            "فرانک", "عمان", "قطر", "سعود", "یمن")


@dataclass
class Period:
    """One printed period of a sheet: its figures, in the page's own unit."""

    date: str
    restated: bool = False
    # A year-to-date total beside the month we show: never the same measure.
    other_span: bool = False
    values: dict = field(default_factory=dict)  # code -> set of figures printed for it
    lines: list = field(default_factory=list)   # (folded label, figure or None), top to bottom


@dataclass
class Page:
    periods: list = field(default_factory=list)
    scale: Decimal | None = None  # page unit -> million Rial
    scale_doubtful: bool = False
    scale_checked: bool = False  # the registered capital on the page agrees with the unit
    undated: bool = False  # a column of figures whose heading prints no date
    consolidated: bool | None = None
    months: int | None = None
    problem: str = ""

    def own(self, period_end):
        return next((p for p in self.periods
                     if p.date == period_end and not p.restated and not p.other_span), None)

    def amount(self, period, code):
        """The one figure printed for `code`, in million Rial, else None."""
        figures = period.values.get(code, ())
        return next(iter(figures)) * self.scale if self.scale and len(figures) == 1 else None


def fold(text):
    """Letters only, with the Arabic forms Codal mixes in written the Persian way."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = text.translate(str.maketrans("يىكةھ", "ییکهه"))
    return "".join(_LETTER.findall(text))


def _digits(text):
    return "".join(str(unicodedata.digit(ch, ch)) for ch in str(text or ""))


def number(text):
    text = re.sub(r"[\s,٬\u200c-\u200f\u202a-\u202e\ufeff]", "", _digits(text)).replace("٫", ".")
    text = text.replace("−", "-")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        return Decimal(text) if _NUMBER.fullmatch(text) else None
    except InvalidOperation:
        return None


def _printed_date(text):
    match = _DATE.search(_digits(text))
    return "{}-{:0>2}-{:0>2}".format(*match.groups()) if match else ""


def _scale(text):
    """Printed unit as a factor to million Rial; None when absent or not ours."""
    text = fold(unescape(text))
    if "ریال" not in text or "میلیارد" in text or any(word in text for word in _FOREIGN):
        return None
    if "میلیونریال" in text:
        return Decimal(1)
    return Decimal("0.001") if "هزارریال" in text else Decimal("0.000001")


def _printed(html, element_id):
    match = re.search(rf'id="{element_id}"[^>]*>(.*?)</(?:span|p|div)>', html, re.S)
    return unescape(re.sub(r"<[^>]+>", " ", match.group(1))).strip() if match else ""


def read_page(content, kind, consolidated=None):
    """Read a saved original; `Page.problem` says why when it cannot be read.

    A page may carry both scopes; `consolidated` picks which sheet to read.
    """
    if content[:4] == b"PK\x03\x04" or content[:5] == b"%PDF-":
        return Page(problem="original is not a web page")
    html = content.decode("utf-8", "replace")
    try:
        return _read_sales(html) if kind == "monthly_sales" else _read_statement(html, kind, consolidated)
    except (AttributeError, KeyError, TypeError, ValueError):
        return Page(problem="original could not be read again")


def _read_statement(html, kind, consolidated):
    start = re.search(r"\bdatasource\s*=\s*(?=\{)", html)
    if not start:
        return Page(problem="no statement data on the saved page")
    source, _ = json.JSONDecoder().raw_decode(html, start.end())
    sheets = [s for s in source.get("sheets") or [] if s and _sheet_kind(s) == kind]
    sheet = next((s for s in sheets if _is_consolidated(s) == consolidated), sheets[0] if sheets else None)
    if sheet is None:
        return Page(problem="this statement is not on the saved page")
    tables = [t for t in sheet.get("tables") or [] if t and t.get("cells")]
    table = max(tables, key=lambda t: len(t["cells"]), default=None)
    if table is None:
        return Page(problem="this statement is empty on the saved page")

    page = Page(consolidated=_is_consolidated(sheet))
    months = re.match(r"\d+", _digits(_printed(html, "ctl00_lblPeriod")))
    page.months = int(months.group()) if months else None
    described, note = table.get("description") or "", _printed(html, "ctl00_pPriceNote")
    # The table's own unit wins; the note above the page covers a table that states none.
    states_unit = re.search("|".join(("ریال", "مبلغ", "مبالغ", *_FOREIGN)), fold(described))
    page.scale = _scale(described if states_unit else note)

    headings, rows = {}, {}
    for cell in table["cells"]:
        column, row = re.fullmatch(r"([A-Z]+)(\d+)", cell["address"]).groups()
        column = (len(column), column)
        if cell.get("cellGroupName") == "Header":
            headings[column] = f"{headings.get(column, '')} {cell.get('value') or ''}"
        else:
            value = cell.get("value")
            rows.setdefault(int(row), []).append((column, "" if value is None else str(value).strip()))
    capital = set()
    by_period = {}
    for column, heading in sorted(headings.items()):
        date = _printed_date(heading)
        if not date:
            if not re.search("درصد|یادداشت", fold(heading)):
                page.undated |= any(number(text) is not None for cells in rows.values()
                                    for c, text in cells if c == column)
            continue
        restated = "تجدیدارائه" in fold(heading)
        period = by_period.setdefault((date, restated), Period(date, restated))
        for _, cells in sorted(rows.items()):
            label = max(((c, text) for c, text in cells if c < column and _LETTER.search(text)),
                        default=(None, ""))[1]
            if not label:
                continue  # an unlabelled running total
            label = fold(label)
            for figure in {number(text) for c, text in cells if c == column} or {None}:
                period.lines.append((label, figure))
                if figure is None:
                    continue
                if label == "سرمایه":
                    capital.add(figure)
                for code, pattern in _LABELS[kind].items():
                    if re.fullmatch(pattern, label):
                        period.values.setdefault(code, set()).add(figure)
    page.periods = list(by_period.values())
    registered = number(_printed(html, "ctl00_lblListedCapital"))
    if page.scale and registered and capital:
        # Capital changes between filings, but never by a factor of 300.
        ratios = [abs(figure) * page.scale / registered for figure in capital if figure]
        page.scale_doubtful = bool(ratios) and all(r > 300 or r < Decimal(1) / 300 for r in ratios)
        page.scale_checked = bool(ratios) and not page.scale_doubtful
    return page


def _is_consolidated(sheet):
    return "تلفیقی" in fold(sheet.get("title_Fa"))


def _sheet_kind(sheet):
    title = fold(sheet.get("title_Fa"))
    if "سودوزیان" in title and "جامع" not in title:
        return "income"
    return "balance" if "وضعیتمالی" in title or "ترازنامه" in title else ""


class _Tables(HTMLParser):
    """Every table as rows of (text, colspan, rowspan), standard library only."""

    def __init__(self):
        super().__init__()
        self.tables, self.cell = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.tables[-1].append([])
        elif tag in ("td", "th") and self.tables and self.tables[-1]:
            span = {k: min(int(v), 256) for k, v in attrs if k in ("colspan", "rowspan") and v}
            self.cell = ["", span.get("colspan", 1), span.get("rowspan", 1)]
            self.tables[-1][-1].append(self.cell)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[0] += data


def _grid(rows):
    """{(row, column): text}, merged cells repeated over the area they cover."""
    grid = {}
    for y, row in enumerate(rows):
        x = 0
        for text, across, down in row:
            while (y, x) in grid:
                x += 1
            for dy in range(down):
                for dx in range(across):
                    grid[y + dy, x + dx] = text.strip()
            x += across
    return grid


def _read_sales(html):
    parser = _Tables()
    parser.feed(html)
    for rows in parser.tables:
        grid = _grid(rows)
        first = next((y for y in range(len(rows)) if grid.get((y, 0), "").endswith(":")
                      or any(number(t) is not None for (r, _), t in grid.items() if r == y)), 0)
        page = Page()
        for x in range(1, max((c for _, c in grid), default=0) + 1):
            heading = " ".join(dict.fromkeys(grid.get((y, x), "") for y in range(first)))
            date = _printed_date(heading)
            if "مبلغفروش" not in fold(heading):
                continue
            if not date:
                page.undated = True
                continue
            period = Period(date, other_span="یکماهه" not in fold(heading))
            for y in range(first, len(rows)):
                label, figure = fold(grid.get((y, 0))), number(grid.get((y, x)))
                if label:
                    period.lines.append((label, figure))
                if label == "جمع" and figure is not None:
                    period.values.setdefault("sales.revenue", set()).add(figure)
            page.periods.append(period)
            if not period.other_span:
                page.scale = _scale(heading)
        if page.periods:
            return page
    return Page(problem="no sales table on the saved page")


def difference(ours, theirs):
    """Why two amounts for one figure differ: "", "sign", "scale" or "value"."""
    if ours == theirs:
        return ""
    if ours == -theirs:
        return "sign"
    if ours and theirs:
        large, small = sorted((abs(ours), abs(theirs)), reverse=True)
        # The larger unit is rounded: 1,234,567 thousand is filed as 1,235 million.
        if any(abs(large / step - small) <= small / 1000 for step in _THOUSANDS):
            return "scale"
    return "value"


def grade(page, shown, *, period_end, consolidated=None, months=None):
    """{code: (outcome, cause)} for each figure on screen, in million Rial."""
    def every(outcome, cause):
        return {code: (outcome, cause) for code in shown}

    if page.problem:
        return every(UNCONFIRMED, page.problem)
    if None not in (page.consolidated, consolidated) and page.consolidated != consolidated:
        return every(WRONG, "consolidated or parent-only")
    if not any(period.date for period in page.periods):
        return every(UNCONFIRMED, "no period printed on the page")
    own = page.own(period_end)
    if own is None and page.undated:
        return every(UNCONFIRMED, "a column with no printed period")
    if own is None or (page.months and months and page.months != months):
        return every(WRONG, "period")
    if page.scale is None:
        return every(UNCONFIRMED, "unit not stated in Rial")

    result = {}
    for code, amount in shown.items():
        printed = {figure * page.scale for figure in own.values.get(code, ())}
        if not printed:
            result[code] = (UNCONFIRMED, "line not found on the page")
        elif amount not in printed:
            elsewhere = {figure * page.scale for period in page.periods if period is not own
                         for figure in period.values.get(code, ())}
            causes = {difference(amount, figure) for figure in printed}
            result[code] = (WRONG, next(
                (cause for cause in ("sign", "scale") if cause in causes),
                "period" if amount in elsewhere else "value",
            ))
        elif len(printed) > 1:
            result[code] = (UNCONFIRMED, "two different figures for one line")
        elif page.scale_doubtful:
            result[code] = (UNCONFIRMED, "printed unit does not fit the registered capital")
        else:
            result[code] = (RIGHT, "")
    return result


def sums(page, kind, shown, period_end):
    """{check: passed} for the accounting rules this sheet has the lines for.

    A figure on screen replaces the page's own, so a wrong one breaks its sum.
    """
    own = page.own(period_end)
    if page.problem or own is None or page.scale is None:
        return {}
    values = {code: page.amount(own, code) for code in own.values} | shown
    checks = {}

    def check(name, whole, *parts):
        amounts = [values.get(code) for code in (whole, *parts)]
        if None not in amounts:
            checks[name] = amounts[0] == sum(amounts[1:])

    if kind == "balance":
        check("assets = liabilities + equity",
              "balance.total_assets", "balance.total_liabilities", "balance.total_equity")
        check("total assets = current + non-current",
              "balance.total_assets", "balance.current_assets", "balance.noncurrent_assets")
        check("total liabilities = current + non-current", "balance.total_liabilities",
              "balance.current_liabilities", "balance.noncurrent_liabilities")
    elif kind == "income":
        if values.get("income.cost_of_revenue") is not None:
            values["cost"] = -abs(values["income.cost_of_revenue"])
        check("gross profit = sales - cost", "income.gross_profit", "income.operating_revenue", "cost")
        check("net profit = continuing + discontinued", "income.net_profit",
              "income.continuing_profit", "income.discontinued_profit")
        if values.get("eps") and values.get("income.net_profit"):
            checks["profit per share has the sign of net profit"] = (
                (values["eps"] > 0) == (values["income.net_profit"] > 0))
    else:
        parts = {label: abs(figure) for label, figure in own.lines if figure is not None}
        names = ("جمعفروشداخلی", "جمعفروشصادراتی", "جمعدرآمدارائهخدمات", "جمعبرگشتازفروش", "تخفیفات")
        if all(name in parts for name in names):
            home, export, services, returned, discounts = (parts[name] for name in names)
            checks["total sales = home + export + services - returns - discounts"] = (
                shown["sales.revenue"]
                == (home + export + services - returned - discounts) * page.scale)
    added = _lines_add_up(page, kind, own, values)
    if added is not None:
        checks["detail lines add up to their subtotals"] = added
    return checks


def _lines_add_up(page, kind, own, values):
    """Whether printed detail lines reach the subtotal under them; None if untestable."""
    codes = _LABELS.get(kind, {})
    group, verdicts = None if kind == "income" else [], []
    for label, figure in own.lines:
        code = next((c for c, pattern in codes.items() if re.fullmatch(pattern, label)), "")
        if code and values.get(code) is not None and figure is not None:
            figure = values[code] / page.scale
        if kind == "income":
            # Gross profit, then each cost line, then operating profit.
            if code == "income.gross_profit" and figure is not None:
                group = [figure]
            elif group and code == "income.operating_profit" and figure is not None:
                verdicts.append(abs(sum(group) - figure) <= len(group))
                break
            elif group and figure is not None:
                group.append(figure)
        elif kind == "balance":
            if figure is None:
                group = []  # a section heading
            elif label.startswith("جمع"):
                if len(group) > 1:
                    # Each line is rounded on its own, so allow one unit per line.
                    verdicts.append(abs(sum(group) - figure) <= len(group))
                group = []
            elif len(group) > 1 and figure and figure == sum(group):
                pass  # "attributable to the parent": a running total, not a line
            else:
                group.append(figure)
    return all(verdicts) if verdicts else None
