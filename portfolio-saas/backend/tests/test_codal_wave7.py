"""Tests for Wave 7 Codal classification and parser expansions."""
from __future__ import annotations

from marketdata.codal_classification import classify_announcement
from marketdata.codal_parsers import ParsedDocument, extract_typed_facts
from marketdata.models import CodalAnnouncement


def test_wave7_unknown_category_titles_classified():
    assert classify_announcement(title="زمانبندی پرداخت سود دوره ۱۲ ماهه") == CodalAnnouncement.Category.ASSEMBLY_DECISION
    assert classify_announcement(title="مهلت استفاده از حق تقدم خرید سهام") == CodalAnnouncement.Category.CAPITAL_INCREASE
    assert classify_announcement(title="صورت وضعیت پورتفوی صندوق سرمایه گذاری") == CodalAnnouncement.Category.PORTFOLIO
    assert classify_announcement(title="تعلیق نماد معاملاتی ناشر") == CodalAnnouncement.Category.GENERAL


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
