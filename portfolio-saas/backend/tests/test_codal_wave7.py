"""Tests for Wave 7 Codal classification and parser expansions."""
from __future__ import annotations

from types import SimpleNamespace

from marketdata.codal_classification import classify_announcement
from marketdata.codal_parsers import ParsedDocument, extract_typed_facts
from marketdata.models import CodalAnnouncement


def _ann(title: str) -> SimpleNamespace:
    return SimpleNamespace(
        title=title,
        code="",
        letter_serial="",
        link="",
        date_title="",
        source_is_audited=None,
    )


def test_wave7_unknown_category_titles_classified():
    assert classify_announcement(_ann("زمانبندی پرداخت سود دوره ۱۲ ماهه"))["category"] == CodalAnnouncement.Category.ASSEMBLY_DECISION
    assert classify_announcement(_ann("مهلت استفاده از حق تقدم خرید سهام"))["category"] == CodalAnnouncement.Category.CAPITAL_INCREASE
    assert classify_announcement(_ann("صورت وضعیت پورتفوی صندوق سرمایه گذاری"))["category"] == CodalAnnouncement.Category.PORTFOLIO
    assert classify_announcement(_ann("تعلیق نماد معاملاتی ناشر"))["category"] == CodalAnnouncement.Category.GENERAL


def test_wave7_extracts_category_8_and_3_kv_facts():
    doc8 = ParsedDocument(
        tables=[{
            "headers": ["شرح", "تعداد سهام", "ارزش بازار"],
            "rows": [["فولاد", "1000", "25000000"]],
            "header_depth": 1,
        }],
        confidence=0.9,
    )
    out8 = extract_typed_facts(doc8, 8, "1405-08-30")
    assert any(f["fact_code"] == "portfolio.shares" for f in out8.facts)
    assert any(f["fact_code"] == "portfolio.market_value" for f in out8.facts)

    doc3 = ParsedDocument(
        tables=[{
            "headers": ["شاخص", "مقدار"],
            "rows": [["جمع فروش", "500000"]],
            "header_depth": 1,
        }],
        confidence=0.9,
    )
    out3 = extract_typed_facts(doc3, 3, "1405-08-30")
    assert any(f["fact_code"] == "sales.quantity" for f in out3.facts)
