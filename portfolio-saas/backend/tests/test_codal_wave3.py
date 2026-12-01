"""Unit tests for Wave 3 Codal classification and typed-fact extraction upgrades."""
from __future__ import annotations

from types import SimpleNamespace

from marketdata.codal_classification import classify_announcement
from marketdata.codal_parsers import ParsedDocument, extract_typed_facts


def test_classify_announcement_recovers_previously_unknown_titles():
    ann1 = SimpleNamespace(
        title="آگهی دعوت از سهامداران به منظور برگزاری کنفرانس الکترونیکی",
        code="",
        letter_type="",
        link="",
        date_title="",
        source_is_audited=None,
    )
    assert classify_announcement(ann1)["category"] == 1

    ann8 = SimpleNamespace(
        title="اطلاعیه درخصوص نرخ بازدهی واحدهای عادی صندوق",
        code="",
        letter_type="",
        link="",
        date_title="",
        source_is_audited=None,
    )
    assert classify_announcement(ann8)["category"] == 8


def test_extract_typed_facts_reads_two_column_kv_table():
    parsed = ParsedDocument(
        tables=[{
            "headers": ["شرح", "مقدار"],
            "header_depth": 1,
            "rows": [
                ["سود تقسیمی هر سهم", "1,250"],
                ["نرخ بازدهی ماهانه", "4.5"],
            ],
        }],
        text="",
    )
    extract_typed_facts(parsed, category=6, period_end="1404-12-29")
    assert len(parsed.facts) == 1
    assert parsed.facts[0]["fact_code"] == "assembly.dividend"
    assert parsed.facts[0]["numeric_value"] == 1250.0


def test_extract_typed_facts_falls_back_to_text_when_tables_unmatched():
    parsed = ParsedDocument(
        tables=[{"headers": ["ستون1", "ستون2"], "header_depth": 1, "rows": [["الف", "ب"]]}],
        text="نرخ بازدهی صندوق در این دوره مثبت بوده است",
    )
    extract_typed_facts(parsed, category=8, period_end="1404-12-29")
    assert len(parsed.facts) == 1
    assert parsed.facts[0]["fact_code"] == "portfolio.return_rate"
