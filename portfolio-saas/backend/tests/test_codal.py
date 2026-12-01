"""The Codal disclosure pipeline: parsing, classification, artifact storage, and the end-to-end extraction path.

Merged from 4 files; each section keeps its original banner.
"""

from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import override_settings
import pytest

from marketdata import codal_parsers
from marketdata import codal_pipeline
from marketdata import codal_storage
from marketdata.codal_classification import (
    TIER_1,
    TIER_2,
    TIER_3,
    classify,
    normalize_title,
    classify_announcement,
)
from marketdata.codal_parsers import ParsedDocument
from marketdata.codal_storage import CodalArtifactRejected, CodalBlockedNetwork
from marketdata.models import CodalAnnouncement
from marketdata.models import CodalArtifact, CodalReport, CodalVerification
from marketdata.models import CodalCandidateFact, CodalExtraction

pytestmark = pytest.mark.django_db


# ----------------------------------------------------------------------
# test_codal_parsers.py
# Unit tests for marketdata/codal_parsers.py: Persian number normalization,
# the longest-keyword-match fix (see _match_fact_code docstring), and that
# parse_pdf degrades to an empty ParsedDocument rather than crashing or OCR'ing
# when there is no text layer.


def test_parse_number_handles_persian_digits_and_thousands_separators():
    assert codal_parsers.parse_number("۱٬۲۳۴٫۵") == Decimal("1234.5")


def test_parse_number_handles_parenthesized_negatives():
    assert codal_parsers.parse_number("(500)") == Decimal("-500")
    assert codal_parsers.parse_number("\u200f(۱٬۲۳۴)\xa0") == Decimal("-1234")


def test_reconcile_monthly_sales_normalizes_arabic_kaf_and_channel_whitespace():
    base = {
        "fact_code": "sales.revenue",
        "unit": "million_rial",
        "currency": "IRR",
        "period_start": "1405-03-01",
        "period_end": "1405-03-31",
    }
    facts = [
        {**base, "numeric_value": Decimal("100"), "dimensions": {"product": "محصول A", "channel": "  فروش  داخلی ", "row_kind": "product", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("100"), "dimensions": {"product": "جمع فروش داخلی", "channel": "", "row_kind": "subtotal", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("0"), "dimensions": {"product": "جمع فروش صادراتی", "channel": "", "row_kind": "subtotal", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("0"), "dimensions": {"product": "جمع درآمد ارائه خدمات", "channel": "", "row_kind": "subtotal", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("0"), "dimensions": {"product": "جمع برگشت از فروش", "channel": "", "row_kind": "subtotal", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("0"), "dimensions": {"product": "تخفیفات", "channel": "", "row_kind": "subtotal", "period_basis": "one_month"}},
        {**base, "numeric_value": Decimal("100"), "dimensions": {"product": "جمع", "channel": "", "row_kind": "total", "period_basis": "one_month"}},
    ]
    assert codal_parsers.reconcile_monthly_sales(facts) is facts[-1]


def test_parse_number_returns_none_for_non_numeric():
    assert codal_parsers.parse_number("سود") is None
    assert codal_parsers.parse_number("این اطلاعیه اصلاحیه اطلاعیه شماره ( ۱۵۱۹۴۶۷ ) است") is None
    assert codal_parsers.parse_number("۱۴۰۵/۰۳/۳۱") is None
    assert codal_parsers.parse_number("1,23") is None


def test_financial_text_line_cannot_publish_a_reference_as_revenue():
    parsed = ParsedDocument(
        text="درآمد: این اطلاعیه اصلاحیه اطلاعیه شماره ( ۱۵۱۹۴۶۷ ) است"
    )
    fact = codal_parsers.extract_typed_facts(parsed, category=2).facts[0]
    assert fact["fact_code"] == "financial.revenue"
    assert fact["numeric_value"] is None
    assert fact["quality"] == "extracted"


def test_statement_title_not_reclassified_by_body_or_audit_flag():
    announcement = _announcement(
        title="صورت های مالی تلفیقی دوره منتهی به ۱۴۰۵/۳/۳۱ (حسابرسی نشده)",
        code="", link_excel="",
    )
    announcement.is_audited = True  # mixed-provenance legacy value
    classified = classify_announcement(
        announcement, parsed_text="شرکت فرعی؛ اصلاحیه گزارش ۱۴۰۴/۱/۳۱"
    )
    assert classified["category"] == CodalAnnouncement.Category.STATEMENTS
    assert classified["is_consolidated"] is True
    assert classified["is_audited"] is False
    assert classified["is_correction"] is False
    assert classified["period_end"] == "1405-03-31"


def test_longest_keyword_match_does_not_collapse_rate_and_revenue_into_quantity():
    fields = codal_parsers.CATEGORY_FIELDS[3]
    assert codal_parsers._match_fact_code("نرخ فروش", fields) == "sales.rate"
    assert codal_parsers._match_fact_code("مبلغ فروش", fields) == "sales.revenue"
    assert codal_parsers._match_fact_code("مقدار فروش", fields) == "sales.quantity"


def test_extract_typed_facts_from_a_table():
    parsed = codal_parsers.ParsedDocument(tables=[{
        "name": "sheet1", "sheet_name": "sheet1",
        "headers": ["محصول", "مقدار فروش", "نرخ فروش"],
        "rows": [["کاما", "۱۰۰", "۲۰۰۰"]],
        "source_coordinates": {},
    }])
    result = codal_parsers.extract_typed_facts(parsed, category=3)
    codes = {fact["fact_code"] for fact in result.facts}
    assert codes == {"sales.quantity", "sales.rate"}
    assert codal_parsers.category_reconciles(result, category=3) is True


def test_realistic_monthly_sales_html_keeps_period_unit_and_source_cell():
    fixture = Path(__file__).parent / "fixtures/codal/monthly_sales_merged_headers.html"
    parsed = codal_parsers.parse_excel(fixture.read_bytes())
    result = codal_parsers.extract_typed_facts(parsed, category=3, period_end="1405-03-31")

    total = [fact for fact in result.facts if fact["fact_code"] == "sales.revenue" and fact["dimensions"]["row_kind"] == "total"]
    assert len(total) == 1
    assert total[0]["numeric_value"] == Decimal("545287525")
    assert total[0]["unit"] == "million_rial"
    assert total[0]["currency"] == "IRR"
    assert total[0]["period_start"] == "1405-03-01"
    assert total[0]["period_end"] == "1405-03-31"
    assert total[0]["source_coordinates"]["row"] == 15
    assert total[0]["source_coordinates"]["column"] == 6
    assert all(fact["numeric_value"] != Decimal("50879260") for fact in result.facts)
    product = next(fact for fact in result.facts if fact["dimensions"]["product"] == "محصولات سرد" and fact["fact_code"] == "sales.revenue")
    assert product["numeric_value"] == Decimal("100340717")
    assert product["dimensions"]["channel"] == "فروش داخلی"
    assert codal_parsers.reconcile_monthly_sales(result.facts) is total[0]

    wrong = [dict(fact) for fact in result.facts]
    wrong_total = next(fact for fact in wrong if fact["dimensions"]["row_kind"] == "total" and fact["fact_code"] == "sales.revenue")
    wrong_total["numeric_value"] += 1
    assert codal_parsers.reconcile_monthly_sales(wrong) is None


def test_unrecognized_multi_period_table_does_not_publish_keyword_facts():
    content = b"<html><table><tr><th colspan='2'>Unknown period</th></tr><tr><th>Product</th><th>Revenue</th></tr><tr><td>X</td><td>123</td></tr></table></html>"
    parsed = codal_parsers.parse_html(content)
    result = codal_parsers.extract_typed_facts(parsed, category=3, period_end="1405-03-31")
    assert result.facts == []


def test_monthly_parser_withholds_non_month_end_inferred_start():
    fixture = Path(__file__).parent / "fixtures/codal/monthly_sales_merged_headers.html"
    content = fixture.read_bytes().replace("۱۴۰۵/۰۳/۳۱".encode(), "۱۴۰۵/۰۳/۳۰".encode())
    parsed = codal_parsers.parse_excel(content)
    result = codal_parsers.extract_typed_facts(parsed, category=3, period_end="1405-03-30")
    assert result.facts == []


def test_category_reconciles_is_false_without_facts():
    parsed = codal_parsers.ParsedDocument()
    assert codal_parsers.category_reconciles(parsed, category=3) is False


def test_parse_pdf_with_no_text_layer_yields_empty_document_not_a_crash():
    from io import BytesIO

    # pypdf ships in requirements.txt (the Codal worker needs it) but is not
    # required to run the rest of the suite on a bare local venv.
    PdfWriter = pytest.importorskip("pypdf").PdfWriter

    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(buffer)

    parsed = codal_parsers.parse_pdf(buffer.getvalue())
    assert parsed.text == ""
    assert parsed.used_ocr is False
    assert parsed.confidence == 1.0


# ----------------------------------------------------------------------
# test_codal_pipeline.py
# marketdata.codal_pipeline.extract_report: the CodalReport.status it picks
# must match the retry policy documented in the module's docstring -- transient
# fetch/store problems retried, a document that fails its own validation not
# retried forever. Network/storage/parsing are mocked. Note that this path spends
# no provider quota at all: codal.ir is not the metered API.


def _announcement(**kwargs):
    defaults = dict(
        symbol="فملی",
        title="گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۴/۰۱/۳۱ (مقدار فروش، نرخ فروش)",
        link_excel="https://excel.codal.ir/report.xlsx",
    )
    defaults.update(kwargs)
    return CodalAnnouncement.objects.create(**defaults)


def test_happy_path_downloads_stores_parses_and_marks_parsed(monkeypatch):
    announcement = _announcement()

    monkeypatch.setattr(
        codal_pipeline, "download_artifact",
        lambda url, kind: (url, "application/vnd.ms-excel", b"fake-bytes"),
    )
    monkeypatch.setattr(
        codal_pipeline, "store_artifact",
        lambda content, content_type, kind: ("codal/sha256/ab/deadbeef.xlsx", "deadbeef"),
    )
    parsed = ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1",
        "headers": ["محصول", "مقدار فروش"],
        "rows": [["کاما", "100"]],
        "source_coordinates": {},
    }])
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: parsed)

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.PARSED
    assert report.quality == CodalReport.Quality.DEGRADED
    assert report.verification_status == CodalVerification.EXTRACTED
    candidate = report.extractions.get().candidates.get()
    assert candidate.verification_status == CodalVerification.EXTRACTED
    assert candidate.raw_value == "100"
    assert result["fact_count"] == 1
    artifact = CodalArtifact.objects.get(report=report)
    assert artifact.fetch_status == CodalArtifact.FetchStatus.STORED
    assert artifact.s3_key == "codal/sha256/ab/deadbeef.xlsx"


def test_monthly_total_is_only_reconciled_fact_after_source_arithmetic(monkeypatch):
    fixture = Path(__file__).parent / "fixtures/codal/monthly_sales_merged_headers.html"
    content = fixture.read_bytes()
    announcement = _announcement(
        title="گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۵/۰۳/۳۱"
    )
    monkeypatch.setattr(
        codal_pipeline, "download_artifact",
        lambda url, kind: (url, "application/vnd.ms-excel", content),
    )
    monkeypatch.setattr(
        codal_pipeline, "store_artifact",
        lambda body, content_type, kind: ("codal/fixture/monthly.html", "a" * 64),
    )

    report, _ = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.PARSED
    assert report.verification_status == CodalVerification.EXTRACTED
    candidates = report.extractions.get().candidates.all()
    reconciled = [c for c in candidates if c.verification_status == CodalVerification.RECONCILED]
    assert len(reconciled) == 1
    assert reconciled[0].fact_code == "sales.revenue"
    assert reconciled[0].numeric_value == Decimal("545287525")
    assert reconciled[0].unit == "million_rial"
    assert reconciled[0].source_coordinates["column"] == 6


def test_monthly_total_with_bad_arithmetic_remains_unverified(monkeypatch):
    fixture = Path(__file__).parent / "fixtures/codal/monthly_sales_merged_headers.html"
    content = fixture.read_bytes().replace("۵۴۵,۲۸۷,۵۲۵".encode(), "۵۴۵,۲۸۷,۵۲۶".encode())
    announcement = _announcement(
        title="گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۵/۰۳/۳۱"
    )
    monkeypatch.setattr(codal_pipeline, "download_artifact", lambda url, kind: (url, "application/vnd.ms-excel", content))
    monkeypatch.setattr(codal_pipeline, "store_artifact", lambda body, content_type, kind: ("codal/fixture/bad.html", "b" * 64))

    report, _ = codal_pipeline.extract_report(announcement.pk)

    assert report.extractions.get().candidates.filter(verification_status=CodalVerification.RECONCILED).count() == 0


def test_reparse_monthly_sales_uses_archive_and_preserves_prior_run(monkeypatch, settings):
    from marketdata.management.commands import reparse_monthly_sales

    fixture = Path(__file__).parent / "fixtures/codal/monthly_sales_merged_headers.html"
    announcement = _announcement(title="گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۵/۰۳/۳۱")
    report = CodalReport.objects.create(
        announcement=announcement,
        category=CodalAnnouncement.Category.PRODUCTION_SALES,
        parser_version="3",
    )
    artifact = CodalArtifact.objects.create(
        report=report, kind=CodalArtifact.Kind.EXCEL,
        source_url=announcement.link_excel,
        s3_key="codal/fixture/monthly.html", checksum_sha256="a" * 64,
        fetch_status=CodalArtifact.FetchStatus.STORED,
    )
    old = CodalExtraction.objects.create(
        report=report, artifact=artifact, checksum_sha256=artifact.checksum_sha256,
        parser_version="3", fact_count=1,
    )
    CodalCandidateFact.objects.create(
        extraction=old, fact_code="sales.revenue", raw_value="unknown",
        verification_status=CodalVerification.EXTRACTED,
    )
    monkeypatch.setattr(reparse_monthly_sales, "load_artifact", lambda _: fixture.read_bytes())
    output = StringIO()
    call_command("reparse_monthly_sales", symbol=announcement.symbol, dry_run=True, stdout=output)
    assert "reconciled_totals=1" in output.getvalue()
    assert report.extractions.count() == 1

    output = StringIO()
    call_command("reparse_monthly_sales", symbol=announcement.symbol, stdout=output)
    assert "reconciled_totals=1" in output.getvalue()
    assert report.extractions.count() == 2
    assert old.candidates.get().verification_status == CodalVerification.EXTRACTED
    certified = report.extractions.get(parser_version=settings.CODAL_PARSER_VERSION).candidates.get(
        verification_status=CodalVerification.RECONCILED,
    )
    assert certified.numeric_value == Decimal("545287525")
    assert certified.period_end == "1405-03-31"
    assert certified.source_coordinates["column"] == 6

    output = StringIO()
    call_command("reparse_monthly_sales", symbol=announcement.symbol, stdout=output)
    assert "skipped=1" in output.getvalue()
    assert report.extractions.count() == 2


def test_network_failure_is_retryable_status(monkeypatch):
    announcement = _announcement()

    def _boom(url, kind):
        raise CodalBlockedNetwork("HTTP503@excel.codal.ir")

    monkeypatch.setattr(codal_pipeline, "download_artifact", _boom)

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.BLOCKED_NETWORK
    assert report.error_code == "no_usable_artifact"


def test_all_artifacts_rejected_is_permanent_not_retryable(monkeypatch):
    announcement = _announcement()

    def _reject(url, kind):
        raise CodalArtifactRejected("invalid_content_signature")

    monkeypatch.setattr(codal_pipeline, "download_artifact", _reject)

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.UNSUPPORTED
    assert report.error_code == "all_artifacts_rejected"


def test_no_artifact_links_is_permanent_not_retryable():
    announcement = _announcement(link_excel="", link="", link_pdf="", link_attachment="")

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.UNSUPPORTED
    assert report.error_code == "no_artifact_links"


def test_artifact_download_spends_no_provider_quota(monkeypatch):
    """Documents come from codal.ir, not from the metered provider.

    Reserving ARCHIVE quota per artifact charged ~1,000 requests/day of BrsApi's
    allowance to a host BrsApi has nothing to do with, and coupled document
    extraction to a budget running out for unrelated reasons.
    """
    from marketdata import quota
    from marketdata.models import ApiRequestQuota

    announcement = _announcement()
    monkeypatch.setattr(
        codal_pipeline, "download_artifact",
        lambda url, kind: (url, "application/vnd.ms-excel", b"x"),
    )
    monkeypatch.setattr(
        codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"),
    )

    codal_pipeline.extract_report(announcement.pk)

    assert not ApiRequestQuota.objects.filter(day=quota.quota_day()).exists()


def test_unreconciled_category_is_needs_review_not_parsed(monkeypatch):
    # A monthly-report title (category resolves via classify_announcement's
    # title fallback) but the artifact's table has no matching columns at all.
    announcement = _announcement(title="گزارش فعالیت ماهانه شرکت")
    monkeypatch.setattr(
        codal_pipeline, "download_artifact",
        lambda url, kind: (url, "application/vnd.ms-excel", b"x"),
    )
    monkeypatch.setattr(
        codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"),
    )
    parsed = ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1",
        "headers": ["ستون نامربوط"], "rows": [["x"]], "source_coordinates": {},
    }])
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: parsed)

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert report.status == CodalReport.Status.NEEDS_REVIEW
    assert report.error_code.startswith("no_typed_facts")
    announcement.refresh_from_db()
    assert announcement.category is None
    assert announcement.category_title == ""


def test_regression_guard_refuses_to_overwrite_good_facts_with_nothing(monkeypatch):
    announcement = _announcement()
    monkeypatch.setattr(
        codal_pipeline, "download_artifact",
        lambda url, kind: (url, "application/vnd.ms-excel", b"x"),
    )
    monkeypatch.setattr(
        codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"),
    )
    good_parse = ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1",
        "headers": ["مقدار فروش"], "rows": [["100"]], "source_coordinates": {},
    }])
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: good_parse)
    report, _ = codal_pipeline.extract_report(announcement.pk)
    assert report.extractions.get().candidates.count() == 1

    # Non-empty (so it passes the "nothing parseable at all" check) but no
    # header matches this category's fact table -- extract_typed_facts yields
    # zero facts, which is exactly the case the regression guard exists for.
    no_match_parse = ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1",
        "headers": ["ستون نامربوط"], "rows": [["x"]], "source_coordinates": {},
    }])
    monkeypatch.setattr(codal_pipeline, "load_artifact", lambda artifact: b"x")
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: no_match_parse)
    report, result = codal_pipeline.extract_report(announcement.pk)

    report.refresh_from_db()
    assert report.extractions.get().candidates.count() == 1
    assert report.status == CodalReport.Status.NEEDS_REVIEW
    assert report.verification_status == CodalVerification.QUARANTINED
    assert result["error_code"] == "extraction_regressed"


def test_archived_bytes_are_reused_and_parser_versions_append(monkeypatch):
    announcement = _announcement()
    calls = []

    def download(url, kind):
        calls.append(url)
        return url, "application/vnd.ms-excel", b"same-bytes"

    monkeypatch.setattr(codal_pipeline, "download_artifact", download)
    monkeypatch.setattr(
        codal_pipeline, "store_artifact", lambda content, content_type, kind: ("key", "checksum")
    )
    monkeypatch.setattr(codal_pipeline, "load_artifact", lambda artifact: b"same-bytes")
    monkeypatch.setattr(
        codal_pipeline, "parse_artifact",
        lambda kind, content: ParsedDocument(tables=[{
            "name": "s1", "sheet_name": "s1", "headers": ["مقدار فروش"],
            "rows": [["100"]], "source_coordinates": {},
        }]),
    )

    report, _ = codal_pipeline.extract_report(announcement.pk)
    first = report.extractions.get()
    codal_pipeline.extract_report(announcement.pk)
    assert report.extractions.count() == 1
    assert len(calls) == 1

    with override_settings(CODAL_PARSER_VERSION="next"):
        codal_pipeline.extract_report(announcement.pk)
    assert report.extractions.count() == 2
    assert report.extractions.get(pk=first.pk).candidates.get().raw_value == "100"
    assert len(calls) == 1


def test_archived_artifact_rejects_changed_bytes(monkeypatch):
    import hashlib
    import io

    artifact = CodalArtifact(
        s3_key="codal/fixture", size_bytes=5,
        checksum_sha256=hashlib.sha256(b"right").hexdigest(),
    )

    class Client:
        def get_object(self, **kwargs):
            return {"Body": io.BytesIO(b"wrong")}

    monkeypatch.setattr(codal_storage, "_client", lambda: Client())
    with pytest.raises(codal_storage.CodalBlockedStorage, match="archive_integrity_mismatch"):
        codal_storage.load_artifact(artifact)


def test_revision_links_only_to_earlier_same_scope_report():
    original = _announcement(date_publish="1405-01-01", time_publish="09:00:00")
    first = _announcement(date_publish="1405-01-02", time_publish="09:00:00")
    second = _announcement(date_publish="1405-01-03", time_publish="09:00:00")
    future = _announcement(date_publish="1405-01-04", time_publish="09:00:00")
    for announcement, correction in (
        (original, False), (first, True), (second, True), (future, True)
    ):
        CodalReport.objects.create(
            announcement=announcement, report_type="Monthly Production & Sales",
            period_end="1404-12-29", is_correction=correction,
        )
    assert codal_pipeline._find_revision(first.report) == original.report
    assert codal_pipeline._find_revision(second.report) == first.report
    assert codal_pipeline._find_revision(original.report) is None


# ----------------------------------------------------------------------
# test_codal_storage.py
# Unit tests (pure functions, no network/S3): SSRF/content validation is the
# security boundary of marketdata/codal_storage.py, and store_artifact's key
# must stay a pure function of the bytes for its dedupe promise to hold.


def test_disallowed_host_is_rejected_before_any_network_call():
    with pytest.raises(codal_storage.CodalArtifactRejected, match="disallowed_url"):
        codal_storage.download_artifact("https://evil.example.com/x.pdf", "pdf")


def test_http_scheme_is_rejected():
    with pytest.raises(codal_storage.CodalArtifactRejected, match="disallowed_url"):
        codal_storage.download_artifact("http://codal.ir/x.pdf", "pdf")


@pytest.mark.parametrize("kind,content,expected", [
    ("pdf", b"%PDF-1.4 ...", True),
    ("pdf", b"not a pdf", False),
    ("excel", b"PK\x03\x04rest", True),
    ("excel", b"nope", False),
    ("html", b"<!doctype html><body>x</body>", True),
    ("html", b"plain text", False),
])
def test_magic_byte_check(kind, content, expected):
    assert codal_storage._valid_magic(kind, content) is expected


def test_store_artifact_key_is_a_pure_function_of_content(monkeypatch):
    calls = {"head": 0, "put": 0}

    class _FakeClient:
        def head_object(self, **kwargs):
            calls["head"] += 1
            raise Exception("NoSuchKey")

        def put_object(self, **kwargs):
            calls["put"] += 1

    monkeypatch.setattr(codal_storage, "_client", lambda: _FakeClient())
    monkeypatch.setattr(codal_storage, "_ensure_bucket", lambda: None)

    key1, checksum1 = codal_storage.store_artifact(b"same bytes", "application/pdf", "pdf")
    key2, checksum2 = codal_storage.store_artifact(b"same bytes", "application/pdf", "pdf")

    assert key1 == key2
    assert checksum1 == checksum2
    assert key1.startswith("codal/sha256/")
    assert key1.endswith(".pdf")
    assert calls["put"] == 2  # fake head_object always "misses" -- key derivation is what's under test


def test_store_artifact_wraps_backend_errors_as_blocked_storage(monkeypatch):
    class _FailingClient:
        def head_object(self, **kwargs):
            raise Exception("miss")

    def _boom():
        raise RuntimeError("bucket unreachable")

    monkeypatch.setattr(codal_storage, "_client", lambda: _FailingClient())
    monkeypatch.setattr(codal_storage, "_ensure_bucket", _boom)

    with pytest.raises(codal_storage.CodalBlockedStorage):
        codal_storage.store_artifact(b"x", "application/pdf", "pdf")


# ----------------------------------------------------------------------
# test_codal_classification.py
# Codal classification: title/category -> (doc_type, tier).
# 
# Unit tests (no DB) for `classify()` and `normalize_title()` -- both are pure
# functions of their arguments. The command tests are integration tests: they
# exercise the real ORM (bulk_update, uniqueness) through `call_command`, which
# is the boundary this task actually needs verified -- the classifier's logic
# is already covered by the unit tests above it.


# --- unit tests: classify() is pure, no django_db marker needed -----------


@pytest.mark.parametrize("title, expected_doc_type, expected_tier", [
    # Tier 1 -- financial statements, audited and unaudited
    ("صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹ (حسابرسی نشده)", "financial_statements", TIER_1),
    ("صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹ (حسابرسی شده)", "financial_statements", TIER_1),
    # Tier 1 -- interim/quarterly report
    ("اطلاعات و صورت‌های مالی میاندوره‌ای دوره ۹ ماهه منتهی به ۱۴۰۳/۰۹/۳۰ (حسابرسی نشده)", "interim_financials", TIER_1),
    # Tier 1 -- monthly production & sales
    ("گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۴/۰۹/۳۰", "production_sales", TIER_1),
    # Tier 2 -- AGM decisions
    ("تصمیمات مجمع عمومی عادی سالیانه دوره ۱۲ ماهه", "agm_decision", TIER_2),
    # Tier 2 -- clarification of a rumour
    ("شفاف سازی در خصوص شایعه، خبر یا گزارش منتشر شده", "clarification", TIER_2),
    # Tier 2 -- explanation of published financials
    ("توضیحات در خصوص اطلاعات و صورت های مالی منتشر شده", "clarification", TIER_2),
    # Tier 3 -- AGM invitation notice
    ("آگهی دعوت به مجمع عمومی عادی سالیانه نوبت دوم", "meeting_notice", TIER_3),
    # Tier 3 -- address change
    ("تغییر نشانی", "address_change", TIER_3),
    # Tier 3 -- compliance grace period
    ("اعطای فرصت به ناشر جهت رعایت دستورالعمل پذیرش اوراق بهادار", "compliance_notice", TIER_3),
])
def test_classify_matches_owner_confirmed_titles(title, expected_doc_type, expected_tier):
    result = classify(title)
    assert result.doc_type == expected_doc_type
    assert result.tier == expected_tier
    assert result.classified_by == "title"


def test_persian_letter_and_zwnj_normalization():
    # Arabic Yeh/Kaf (U+064A, U+0643) must read the same as Persian Yeh/Keheh
    # (U+06CC, U+06A9); built via translate() on explicit code points so the
    # test does not depend on which glyph an editor happened to save.
    persian_title = "صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹ (حسابرسی نشده)"
    to_arabic = str.maketrans({"ی": "ي", "ک": "ك"})
    arabic_variant = persian_title.translate(to_arabic)
    assert classify(persian_title).doc_type == "financial_statements"
    assert classify(arabic_variant).doc_type == "financial_statements"
    # ZWNJ inside "صورت‌های" must not break the "صورتهای مالی" keyword match --
    # already exercised above since persian_title itself carries the ZWNJ.
    assert "‌" in persian_title


def test_persian_indic_digit_folding():
    assert normalize_title("۱۲۳٤٥") == "12345"  # Persian-Indic then Arabic-Indic
    assert normalize_title("سال ۱۴۰۴") == "سال 1404"


def test_provider_category_wins_over_title_guess():
    # A title with no recognizable keyword, but the provider says category 5
    # (Auditor Notes & Opinion) -- category must win, not fall through to "other".
    result = classify("چیزی که هیچ کلیدواژه‌ای ندارد", category=5, category_title="Auditor Notes & Opinion")
    assert result == ("auditor_opinion", TIER_2, "category")


def test_provider_category_overrides_a_contradicting_title():
    # Title reads like a financial statement, but category 6 (Assembly Decision)
    # is the provider's own ground truth and must still win.
    result = classify("صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹", category=6)
    assert result.doc_type == "agm_decision"
    assert result.tier == TIER_2
    assert result.classified_by == "category"


@pytest.mark.parametrize("title", [
    "یک عنوان کاملا ناشناخته و بی‌ربط",
    "",
    None,
    "1234567890",
    "!@#$%^&*()",
])
def test_unknown_or_degenerate_titles_land_in_tier_3_without_crashing(title):
    result = classify(title)
    assert result.tier == TIER_3
    assert result.doc_type in {"other"} or result.classified_by == "title"


# --- integration tests: the management command touches the real ORM -------


def _make(symbol, code, title, category=None, date_publish="1404-01-01"):
    return CodalAnnouncement.objects.create(
        symbol=symbol, code=code, title=title, category=category,
        source_category=category,
        date_publish=date_publish,
    )


@pytest.mark.django_db
def test_classify_command_labels_rows_and_is_idempotent():
    _make("TEST1", "C1", "صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹ (حسابرسی شده)")
    _make("TEST1", "C2", "آگهی دعوت به مجمع عمومی عادی سالیانه نوبت دوم")
    _make("TEST1", "C3", "چیز عجیب و غریب", category=None)
    _make("TEST1", "C4", "irrelevant title", category=5)  # provider category wins

    call_command("classify_codal_announcements")

    rows = {r.code: r for r in CodalAnnouncement.objects.filter(symbol="TEST1")}
    assert rows["C1"].doc_type == "financial_statements"
    assert rows["C1"].tier == TIER_1
    assert rows["C2"].doc_type == "meeting_notice"
    assert rows["C2"].tier == TIER_3
    assert rows["C3"].doc_type == "other"
    assert rows["C3"].tier == TIER_3
    assert rows["C3"].classified_by == "default"
    assert rows["C4"].doc_type == "auditor_opinion"
    assert rows["C4"].classified_by == "category"

    # Re-running must be a no-op: same rows, same values, no duplicates created.
    before = list(
        CodalAnnouncement.objects.filter(symbol="TEST1")
        .order_by("code")
        .values("code", "doc_type", "tier", "classified_by")
    )
    call_command("classify_codal_announcements")
    after = list(
        CodalAnnouncement.objects.filter(symbol="TEST1")
        .order_by("code")
        .values("code", "doc_type", "tier", "classified_by")
    )
    assert before == after
    assert CodalAnnouncement.objects.filter(symbol="TEST1").count() == 4


@pytest.mark.django_db
def test_classify_command_dry_run_writes_nothing():
    _make("TEST2", "C1", "تغییر نشانی")
    call_command("classify_codal_announcements", "--dry-run")
    row = CodalAnnouncement.objects.get(symbol="TEST2", code="C1")
    assert row.tier is None
    assert row.doc_type == ""


@pytest.mark.django_db
def test_classify_command_does_not_treat_legacy_report_category_as_provider():
    row = _make("TEST2", "C2", "صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹")
    row.category = CodalAnnouncement.Category.AUDITOR_REPORT
    row.category_title = "Auditor Notes & Opinion"
    row.save(update_fields=["category", "category_title"])

    call_command("classify_codal_announcements")

    row.refresh_from_db()
    assert row.doc_type == "financial_statements"
    assert row.classified_by == "title"


@pytest.mark.django_db
def test_coverage_report_runs_read_only_and_reports_json(capsys):
    _make("TEST3", "C1", "صورت‌های مالی سال مالی منتهی به ۱۴۰۴/۱۲/۲۹ (حسابرسی شده)", date_publish="1404-06-01")
    _make("TEST3", "C2", "تغییر نشانی", date_publish="1404-06-02")
    _make("TEST4", "C1", "تغییر نشانی", date_publish="1404-06-02")  # no Tier-1 doc at all
    call_command("classify_codal_announcements")
    capsys.readouterr()  # discard the classify command's own stdout

    call_command("codal_coverage_report", "--json")
    captured = capsys.readouterr()
    import json
    payload = json.loads(captured.out)
    assert payload["tiers"]["1"]["symbols"] == 1
    assert "TEST4" in payload["symbols_without_tier1"]["symbols"]
    assert "TEST3" not in payload["symbols_without_tier1"]["symbols"]

    # No rows must have been mutated by a read-only report.
    row = CodalAnnouncement.objects.get(symbol="TEST3", code="C1")
    assert row.tier == TIER_1


def test_material_disclosure_is_tier_2_by_owner_decision():
    """Pinned: ~6% of all announcements, so its tier drives fetch priority.

    Confirmed with the owner on 2026-08-14. It is NOT covered by the original
    three-tier brief, so without this test it would drift back to the Tier-3
    default the first time the keyword table is reordered.
    """
    result = classify("افشای اطلاعات بااهمیت - گروه الف", None, "")

    assert result.doc_type == "material_disclosure"
    assert result.tier == 2


def test_the_three_types_left_at_tier_3_stay_there():
    """Also an owner decision: dividend schedule, board report, board changes."""
    for title in (
        "زمانبندی پرداخت سود دوره ۱۲ ماهه",
        "گزارش فعالیت هیئت مدیره دوره ۱۲ ماهه",
        "تغییرات در ترکیب اعضای هیئت مدیره",
    ):
        assert classify(title, None, "").tier == 3, title


# ----------------------------------------------------------------------
# Event-driven extraction and the codal.ir reachability breaker.
#
# The extractor used to be a 200-row batch on a six-hourly cron against a backlog
# of ~74,000 announcements, and every attempt reserved BrsApi quota it had no
# business spending. Meanwhile codal.ir was unreachable from the then-production
# Frankfurt host (TCP 443 timed out), so ~986 of those attempts a day were
# guaranteed to fail at connect. Work now starts at ingest time, and a dead origin parks itself.


def test_ingesting_a_new_announcement_queues_its_extraction(monkeypatch, settings):
    """"As soon as a downloadable document appears" -- no waiting for a cron."""
    settings.CODAL_ENABLED = True
    from marketdata import ingest

    queued = []
    monkeypatch.setattr(
        "marketdata.tasks.extract_codal_report.delay", lambda pk: queued.append(pk)
    )
    monkeypatch.setattr("marketdata.tasks._queue_slots", lambda queue, limit: (limit, 0))
    payload = {"announcement": [{
        "l18": "فملی", "l30": "ملی مس", "title": "گزارش فعالیت ماهانه",
        "code": "1", "category": 1, "category_title": "ماهانه",
        "date_title": "1404-01-31", "date_send": "1404-02-01", "time_send": "10:00:00",
        "date_publish": "1404-02-01", "time_publish": "10:00:00",
        "link_excel": "https://excel.codal.ir/r.xlsx",
    }]}

    created, _ = ingest.ingest_codal(payload)

    assert created == 1
    assert queued == list(
        CodalAnnouncement.objects.values_list("id", flat=True)
    )


def test_event_enqueue_matches_symbol_and_code_as_a_pair(monkeypatch, settings):
    settings.CODAL_ENABLED = True
    from marketdata import ingest

    exact = _announcement(symbol="A", code="1")
    paired = _announcement(symbol="B", code="2")
    cross = _announcement(symbol="A", code="2")
    queued = []
    monkeypatch.setattr(
        "marketdata.tasks.extract_codal_report.delay", lambda pk: queued.append(pk)
    )
    monkeypatch.setattr("marketdata.tasks._queue_slots", lambda queue, limit: (limit, 0))

    assert ingest._enqueue_codal_extractions([
        CodalAnnouncement(symbol="A", code="1"),
        CodalAnnouncement(symbol="B", code="2"),
    ]) == 2
    assert queued == [exact.pk, paired.pk]
    assert cross.pk not in queued


def test_reingesting_the_same_announcement_queues_nothing_new(monkeypatch):
    """Idempotence comes from report__isnull, not from the bulk_create count."""
    from marketdata import ingest

    queued = []
    monkeypatch.setattr(
        "marketdata.tasks.extract_codal_report.delay", lambda pk: queued.append(pk)
    )
    announcement = _announcement(code="7", date_publish="1404-02-01", time_publish="10:00:00")
    CodalReport.objects.create(announcement=announcement)

    assert ingest._enqueue_codal_extractions([announcement]) == 0
    assert queued == []


def test_an_unreachable_origin_stops_enqueueing_instead_of_retrying(monkeypatch, settings):
    """A network path that is down is not 74,000 individual document failures."""
    settings.CODAL_ENABLED = True
    from marketdata import tasks
    from marketdata.models import WorkflowRun

    monkeypatch.setattr(
        "marketdata.codal_storage.origin_unreachable", lambda: True
    )
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(
        "marketdata.tasks.extract_codal_report.delay",
        lambda pk: pytest.fail("must not enqueue against a dead origin"),
    )

    assert tasks.queue_codal_extractions() == 0
    run = WorkflowRun.objects.get(workflow="queue_codal_extractions")
    assert run.outcome == WorkflowRun.Outcome.SKIPPED
    assert run.error_code == "origin_unreachable"


def test_codal_sweeper_skips_announcements_already_pending(monkeypatch, settings):
    settings.CODAL_ENABLED = True
    from marketdata import tasks

    pending = _announcement(symbol="A", code="pending")
    fresh = _announcement(symbol="B", code="fresh")
    queued = []
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: False)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (1, 1))
    monkeypatch.setattr(tasks, "_pending_codal_ids", lambda: {pending.pk})
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: queued.append(pk))

    assert tasks.queue_codal_extractions() == 1
    assert queued == [fresh.pk]


def test_pending_codal_ids_decode_broker_messages(monkeypatch):
    import base64
    import json

    from marketdata import tasks

    def message(task, args):
        return json.dumps({
            "headers": {"task": task},
            "properties": {"body_encoding": "base64"},
            "body": base64.b64encode(json.dumps([args, {}, {}]).encode()).decode(),
        }).encode()

    class Broker:
        def lrange(self, queue, start, stop):
            assert (queue, start, stop) == ("codal", 0, -1)
            return [
                message("marketdata.tasks.extract_codal_report", [42]),
                message("marketdata.tasks.extract_codal_report", [42]),
                message("marketdata.tasks.extract_codal_report", [43]),
            ]

    monkeypatch.setattr("redis.Redis.from_url", lambda _: Broker())
    assert tasks._pending_codal_ids() == {42, 43}

    monkeypatch.setattr(Broker, "lrange", lambda *args: [b"bad-json"])
    with pytest.raises(ValueError):
        tasks._pending_codal_ids()


def test_a_rejected_document_does_not_trip_the_origin_breaker(monkeypatch):
    """The origin answered; this file is just unusable. Only connect-level
    failures are evidence about the network."""
    tripped = []
    monkeypatch.setattr(codal_storage, "_record_origin_failure", lambda: tripped.append(1))
    monkeypatch.setattr(codal_storage, "_record_origin_success", lambda: None)

    class _Response:
        is_redirect = is_permanent_redirect = False
        status_code = 200
        headers = {"Content-Type": "text/plain"}

        def raise_for_status(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(
        codal_storage.requests.Session, "get", lambda *a, **kw: _Response()
    )
    with pytest.raises(CodalArtifactRejected):
        codal_storage.download_artifact("https://codal.ir/x.pdf", "pdf")
    assert tripped == []


def test_a_captcha_challenge_is_never_stored_and_parks_the_origin(monkeypatch):
    """codal.ir answers a busy client with a CAPTCHA page as HTTP 200 text/html,
    which an html artifact would otherwise accept as the filing itself."""
    from pathlib import Path

    from marketdata.codal_storage import CodalBlockedNetwork

    page = (Path(__file__).parent / "fixtures/codal_direct/captcha_challenge.html").read_bytes()
    parked = []
    monkeypatch.setattr(codal_storage, "origin_unreachable", lambda **kw: False)
    monkeypatch.setattr(codal_storage, "_park_origin", lambda *a: parked.append(1))
    monkeypatch.setattr(codal_storage, "_record_origin_success", lambda: None)

    class _Response:
        is_redirect = is_permanent_redirect = False
        status_code = 200
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield page

        def close(self):
            pass

    monkeypatch.setattr(
        codal_storage.requests.Session, "get", lambda *a, **kw: _Response()
    )
    with pytest.raises(CodalBlockedNetwork, match="captcha_challenge@codal.ir"):
        codal_storage.download_artifact(
            "https://codal.ir/Reports/Decision.aspx?LetterSerial=x", "html"
        )
    assert parked == [1]


def test_recovery_probe_is_single_flight(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.values = {codal_storage._BREAKER_PROBE_PENDING_KEY: "1"}

        def get(self, key):
            return self.values.get(key)

        def set(self, key, value, *, ex, nx):
            if nx and key in self.values:
                return False
            self.values[key] = value
            return True

    client = FakeRedis()
    monkeypatch.setattr(codal_storage, "_breaker_client", lambda: client)

    assert codal_storage.origin_unreachable(probe=True) is False
    assert codal_storage.origin_unreachable(probe=True) is True


def test_disabled_codal_enqueues_nothing_at_ingest(monkeypatch, settings):
    """Dormant is enforced at the source, not just at the worker.

    With no codal worker running, anything still enqueued would pile up in Redis
    forever. Ingest is where announcements enter the system, so it is where the
    flag has to bite.
    """
    from marketdata import ingest

    settings.CODAL_ENABLED = False
    monkeypatch.setattr(
        "marketdata.tasks.extract_codal_report.delay",
        lambda pk: pytest.fail("a disabled subsystem must not enqueue work"),
    )
    row = _announcement(symbol="A", code="1")
    assert ingest._enqueue_codal_extractions([row]) == 0
    # The announcement itself is untouched -- only the extraction is switched off.
    assert CodalAnnouncement.objects.filter(pk=row.pk).exists()


def test_disabled_codal_sweeper_reports_why_it_skipped(settings):
    """The ledger should say `codal_disabled`, not look like a silent success."""
    from marketdata import tasks
    from marketdata.models import WorkflowRun

    settings.CODAL_ENABLED = False
    assert tasks.queue_codal_extractions() == 0
    run = WorkflowRun.objects.filter(workflow="queue_codal_extractions").latest("id")
    assert (run.outcome, run.error_code) == (WorkflowRun.Outcome.SKIPPED, "codal_disabled")


def test_parse_number_guards_against_numeric_overflow():
    """Numbers with absolute value >= 10^26 exceed DecimalField(38, 12) and must return None."""
    from marketdata.codal_parsers import parse_number

    huge_number_str = "1" + "0" * 27
    assert parse_number(huge_number_str) is None

    valid_number_str = "123,456,789"
    assert parse_number(valid_number_str) == 123456789


def test_parse_excel_handles_html_workbook():
    """Codal often renders Excel as HTML tables with Office XML namespaces."""
    from marketdata.codal_parsers import parse_excel
    from marketdata.codal_storage import _valid_magic

    html_excel = b'<html xmlns:x="urn:schemas-microsoft-com:office:excel"><body><table><tr><th>\xd9\x85\xd8\xa8\xd9\x84\xd8\xba</th></tr><tr><td>1000</td></tr></table></body></html>'
    assert _valid_magic("excel", html_excel) is True
    parsed = parse_excel(html_excel)
    assert len(parsed.tables) == 1
    assert parsed.tables[0]["headers"] == ["مبلغ"]
    assert parsed.tables[0]["rows"] == [["1000"]]


def test_recompress_rewrites_only_verified_objects(monkeypatch):
    """docs/STORAGE-POLICY.md: recompression re-puts identical bytes, never altered ones."""
    import hashlib
    import json

    from marketdata.management.commands import recompress_codal_objects as cmd

    good, bad = b"<html>ok</html>", b"<html>changed</html>"
    store = {"k/good": good, "k/bad": bad}
    puts = []

    class NoSuchKey(Exception):
        pass

    class FakeClient:
        exceptions = type("E", (), {"NoSuchKey": NoSuchKey})

        def get_object(self, Bucket, Key):
            if Key not in store:
                raise NoSuchKey(Key)
            return {"Body": type("B", (), {"read": lambda _self: store[Key]})()}

        def put_object(self, Bucket, Key, Body, ContentType):
            puts.append((Key, Body))

    monkeypatch.setattr(cmd, "_client", FakeClient)
    report = CodalReport.objects.create(
        announcement=_announcement(title="x"),
        category=CodalAnnouncement.Category.PRODUCTION_SALES, parser_version="3")
    for key, checksum in (("k/good", hashlib.sha256(good).hexdigest()),
                          ("k/bad", hashlib.sha256(good).hexdigest()),
                          ("k/gone", "c" * 64)):
        CodalArtifact.objects.create(
            report=report, kind=CodalArtifact.Kind.HTML, source_url=f"https://codal.ir/{key}",
            s3_key=key, checksum_sha256=checksum, content_type="text/html",
            fetch_status=CodalArtifact.FetchStatus.STORED)

    out = StringIO()
    call_command("recompress_codal_objects", stdout=out)

    result = json.loads(out.getvalue().strip().splitlines()[-1])
    assert (result["rewritten"], result["checksum_mismatch"], result["missing"]) == (1, 1, 1)
    assert puts == [("k/good", good)]


def test_codal_letter_code_outranks_the_title():
    """ن-10 is Codal's own "financial statements" code; ن-26 is a clarification
    about them, whose title still says "صورت های مالی"."""
    from marketdata.codal_classification import classify_announcement

    investment_co = _announcement(code="ن-10", title="اطلاعات و صورتهای مالی میاندوره ای شرکت سرمایه گذاری نمونه")
    clarification = _announcement(code="ن-26", title="توضیحات در خصوص اطلاعات و صورت های مالی منتشر شده")

    assert classify_announcement(investment_co)["category"] == CodalAnnouncement.Category.STATEMENTS
    assert classify_announcement(clarification)["category"] == CodalAnnouncement.Category.GENERAL


def test_a_parser_upgrade_reaches_finished_reports_statements_first(monkeypatch, settings):
    """PARSED is terminal for retries, so 104k reports sat on parser v2."""
    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "4"
    settings.CODAL_STATEMENT_PARSER_VERSION = "5"
    from marketdata import tasks

    sales = _announcement(symbol="A", code="ن-30", date_publish="1405-07-10")
    statement = _announcement(symbol="B", code="ن-10", date_publish="1400-01-01")
    current = _announcement(symbol="C", code="ن-10", date_publish="1405-07-11")
    annual = _announcement(symbol="D", code="ن-10", date_publish="1399-01-01",
                           title="صورت‌های مالی سال مالی منتهی به ۱۳۹۸/۱۲/۲۹ (حسابرسی شده)")
    for row, version in ((sales, "2"), (statement, "2"), (current, "5"), (annual, "2")):
        CodalReport.objects.create(announcement=row, status=CodalReport.Status.PARSED, parser_version=version)
    queued = []
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: False)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: queued.append(pk))

    assert tasks.queue_codal_extractions() == 3
    # Year-end statements build the sales/profit history; interim ones refine it.
    assert queued == [annual.pk, statement.pk, sales.pk]


def test_legacy_facts_do_not_block_a_reparse(monkeypatch):
    """The old pipeline's facts (mostly a disclosure date) are not a prior result."""
    from marketdata.models import CodalFact

    announcement = _announcement()
    report = CodalReport.objects.create(announcement=announcement, parser_version="2")
    CodalFact.objects.create(report=report, fact_code="disclosure.date", text_value="1404/01/31")
    monkeypatch.setattr(codal_pipeline, "download_artifact", lambda url, kind: (url, "application/vnd.ms-excel", b"x"))
    monkeypatch.setattr(codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"))
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1", "headers": ["ستون نامربوط"], "rows": [["x"]], "source_coordinates": {},
    }]))

    report, result = codal_pipeline.extract_report(announcement.pk)

    assert result.get("error_code") != "extraction_regressed"
    assert report.extractions.count() == 1


def test_a_rejected_artifact_is_not_downloaded_again(monkeypatch):
    announcement = _announcement(link_excel="", link_attachment="https://codal.ir/a.zip", link="https://codal.ir/r.aspx")
    report = CodalReport.objects.create(announcement=announcement)
    CodalArtifact.objects.create(report=report, kind=CodalArtifact.Kind.ATTACHMENT, source_url="https://codal.ir/a.zip",
                                 fetch_status=CodalArtifact.FetchStatus.REJECTED, error_code="invalid_content_type")
    fetched = []
    monkeypatch.setattr(codal_pipeline, "download_artifact", lambda url, kind: fetched.append(kind) or (url, "text/html", b"<html></html>"))
    monkeypatch.setattr(codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"))

    codal_pipeline.extract_report(announcement.pk)

    assert CodalArtifact.Kind.ATTACHMENT not in fetched


def test_a_statement_the_parser_cannot_read_says_why():
    from marketdata.codal_statements import statement_abstain_reason

    assert statement_abstain_reason(_V7_PAGE, title="صورتهای مالی") == "no_statement_sheet"
    assert statement_abstain_reason(b"<html></html>", title="صورتهای مالی") == "no_datasource"
    assert statement_abstain_reason(b"", title="صورتهای مالی (شرکت فرعی)") == "subsidiary"


_V7_PAGE = (b'<html><input id="ctl00_txbSymbol" value="x"><script>var datasource = '
            b'{"title_En": "FinancialStatement-Listed-Product-V7"};</script></html>')


def _statement_run(monkeypatch, parsed):
    announcement = _announcement(code="ن-10", title="صورتهای مالی", link_excel="", link_pdf="",
                                 link_attachment="", link="https://codal.ir/r.aspx")
    monkeypatch.setattr(codal_pipeline, "download_artifact", lambda url, kind: (url, "text/html", _V7_PAGE))
    monkeypatch.setattr(codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"))
    if parsed is not None:
        monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: parsed)
    return codal_pipeline.extract_report(announcement.pk)


def test_a_script_only_statement_page_still_says_why(monkeypatch):
    """The page has no visible table or text, only `var datasource`."""
    report, _ = _statement_run(monkeypatch, ParsedDocument())

    assert report.error_code == "statement:no_statement_sheet"


def test_keyword_facts_do_not_hide_the_statement_parsers_refusal(monkeypatch):
    monkeypatch.setattr(codal_pipeline, "category_reconciles", lambda parsed, category: True)
    report, _ = _statement_run(monkeypatch, ParsedDocument(tables=[{
        "name": "s1", "sheet_name": "s1", "headers": ["درآمدهای عملیاتی"], "rows": [["1"]], "source_coordinates": {},
    }]))

    assert report.status == CodalReport.Status.NEEDS_REVIEW
    assert report.error_code == "statement:no_statement_sheet"


def test_archived_reparses_run_while_the_origin_is_down(monkeypatch, settings):
    """Re-parsing reads MinIO; only downloads need codal.ir."""
    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "4"
    settings.CODAL_STATEMENT_PARSER_VERSION = "5"
    from marketdata import tasks

    archived = _announcement(symbol="A", code="ن-30")
    half = _announcement(symbol="B", code="ن-30")
    _announcement(symbol="C", code="ن-30")  # never attempted: needs a download
    for row, statuses in ((archived, ("stored", "rejected")), (half, ("stored", "pending"))):
        report = CodalReport.objects.create(announcement=row, status=CodalReport.Status.PARSED, parser_version="2")
        for i, status in enumerate(statuses):
            CodalArtifact.objects.create(report=report, kind=CodalArtifact.Kind.HTML,
                                         source_url=f"https://codal.ir/{row.symbol}{i}", fetch_status=status)
    queued = []
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: True)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: queued.append(pk))

    assert tasks.queue_codal_extractions() == 1
    assert queued == [archived.pk]


def test_a_report_the_extractor_stamped_generic_is_not_reselected(monkeypatch, settings):
    """The extractor's classifier decides the version; the sweep must accept it."""
    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "4"
    settings.CODAL_STATEMENT_PARSER_VERSION = "5"
    from marketdata import tasks

    # A let58 investment company: the classifier itself still calls it portfolio.
    row = _announcement(symbol="A", code="ن-10", link="https://codal.ir/Reports/Decision.aspx?LetterSerial=x&let58",
                        title="صورت وضعیت پرتفوی شرکت سرمایه گذاری نمونه")
    CodalReport.objects.create(announcement=row, status=CodalReport.Status.NEEDS_REVIEW, parser_version="4",
                               category=CodalAnnouncement.Category.PORTFOLIO)
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: False)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: pytest.fail("re-selected"))

    assert tasks.queue_codal_extractions() == 0


def test_a_statement_once_filed_as_generic_is_requeued_once(monkeypatch, settings):
    """ن-10 now outranks the title; earlier generic-v4 runs need the statement parser."""
    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "4"
    settings.CODAL_STATEMENT_PARSER_VERSION = "5"
    from marketdata import tasks

    row = _announcement(symbol="A", code="ن-10", title="صورتهای مالی میاندوره ای")
    report = CodalReport.objects.create(announcement=row, status=CodalReport.Status.PARSED,
                                        parser_version="4", category=CodalAnnouncement.Category.PORTFOLIO)
    queued = []
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: False)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: queued.append(pk))

    assert tasks.queue_codal_extractions() == 1 and queued == [row.pk]
    CodalReport.objects.filter(pk=report.pk).update(parser_version="5", category=2)
    assert tasks.queue_codal_extractions() == 0


def test_a_clarification_once_run_as_a_statement_is_requeued_once(monkeypatch, settings):
    """ن-26 now outranks its "صورت های مالی" title: statement-v5 runs need the generic parser."""
    settings.CODAL_ENABLED = True
    settings.CODAL_PARSER_VERSION = "4"
    settings.CODAL_STATEMENT_PARSER_VERSION = "5"
    from marketdata import tasks

    row = _announcement(symbol="A", code="ن-26", title="توضیحات در خصوص اطلاعات و صورت های مالی منتشر شده")
    report = CodalReport.objects.create(announcement=row, status=CodalReport.Status.PARSED,
                                        parser_version="5", category=2)
    queued = []
    monkeypatch.setattr("marketdata.codal_storage.origin_unreachable", lambda: False)
    monkeypatch.setattr(tasks, "_queue_slots", lambda queue, limit: (5, 0))
    monkeypatch.setattr(tasks.extract_codal_report, "delay", lambda pk: queued.append(pk))

    assert tasks.queue_codal_extractions() == 1 and queued == [row.pk]
    CodalReport.objects.filter(pk=report.pk).update(parser_version="4", category=CodalAnnouncement.Category.GENERAL)
    assert tasks.queue_codal_extractions() == 0


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])  # a UTF-8 BOM is still HTML
def test_an_html_excel_export_says_why(monkeypatch, prefix):
    announcement = _announcement(code="ن-10", title="صورتهای مالی", link_excel="https://excel.codal.ir/r.xls",
                                 link_pdf="", link_attachment="", link="")
    monkeypatch.setattr(codal_pipeline, "download_artifact", lambda url, kind: (url, "application/vnd.ms-excel", prefix + _V7_PAGE))
    monkeypatch.setattr(codal_pipeline, "store_artifact", lambda content, content_type, kind: ("k", "c"))
    monkeypatch.setattr(codal_pipeline, "parse_artifact", lambda kind, content: ParsedDocument())

    report, _ = codal_pipeline.extract_report(announcement.pk)

    assert report.error_code == "statement:no_statement_sheet"


def test_a_direct_attachment_is_a_document_but_the_index_page_is_not():
    direct = _announcement(link_attachment="https://codal.ir/DownloadFile.aspx?id=1", has_attachment=True)
    index = _announcement(symbol="x", link_attachment="https://codal.ir/Reports/Attachment.aspx?LetterSerial=a")
    assert (CodalArtifact.Kind.ATTACHMENT, direct.link_attachment) in codal_pipeline._artifact_sources(direct)
    assert CodalArtifact.Kind.ATTACHMENT not in {kind for kind, _ in codal_pipeline._artifact_sources(index)}


@pytest.mark.django_db
def test_a_link_replaced_during_extraction_leaves_the_report_requeued(monkeypatch):
    announcement = CodalAnnouncement.objects.create(
        symbol="فولاد", code="ن-10", title="x", date_publish="1404-07-02", link="https://codal.ir/a",
    )

    def run(pk):
        # A re-crawl lands while this run is fetching the old document.
        CodalAnnouncement.objects.filter(pk=pk).update(link="https://codal.ir/b")
        report = CodalReport.objects.create(announcement_id=pk, status=CodalReport.Status.PARSED)
        return report, {}

    monkeypatch.setattr(codal_pipeline, "_extract_report", run)
    report, _ = codal_pipeline.extract_report(announcement.pk)
    assert report.status == CodalReport.Status.FAILED and report.error_code == "new_document_listed"
