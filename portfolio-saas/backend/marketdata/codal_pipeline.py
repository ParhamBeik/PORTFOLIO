"""Orchestrates one Codal announcement's extraction: download every declared
artifact, store what downloads clean, parse the first usable one, extract
typed facts. Ported from the pipeline stripped in commit 2ea22be, storage
swapped to S3/MinIO (codal_storage.py), OCR intentionally left out (see
codal_parsers.py).

Retry policy lives entirely in the CodalReport.status this module chooses,
because that status is exactly what `queue_codal_extractions` (tasks.py)
reads to decide what to requeue:

* BLOCKED_NETWORK / BLOCKED_STORAGE -- transient (a fetch/store failed, not
  the document itself). Retried automatically on the next queue_codal_
  extractions pass.
* FAILED -- an unclassified exception. Also retried; treated as transient
  until proven otherwise, since a new exception type is more likely a bug
  worth re-observing than a permanent dead end.
* UNSUPPORTED -- permanent: every artifact failed its own content check
  (bad magic bytes, disallowed host, oversized, zip bomb), the announcement
  has no artifact links at all, or nothing parseable came out of what did
  download. A network retry cannot fix a document that fails its own
  validation. Never requeued.
* PARSED / NEEDS_REVIEW -- terminal successes (NEEDS_REVIEW means "parsed
  but the category's fact rules found nothing," which is a parser-coverage
  question, not a fetch problem).
"""
import re
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .codal_classification import classify_announcement
from .codal_parsers import (
    ParsedDocument,
    looks_like_html,
    category_reconciles, extract_typed_facts, parse_artifact, reconcile_monthly_sales,
)
from .codal_storage import (
    CodalArtifactRejected,
    CodalBlockedNetwork,
    CodalBlockedStorage,
    _absolute_url,
    download_artifact,
    claim_refetch,
    is_origin_notice,
    load_artifact,
    store_artifact,
)
from .codal_statements import parse_statement, statement_abstain_reason, statement_sheet_urls
from .models import (
    CodalArtifact,
    CodalCandidateFact,
    CodalExtraction,
    CodalReport,
    CodalVerification,
)


class CodalExtractionRegressed(RuntimeError):
    """A re-parse produced less than what is already stored."""


_RETRYABLE_FETCH = {
    CodalArtifact.FetchStatus.BLOCKED_NETWORK: CodalReport.Status.BLOCKED_NETWORK,
    CodalArtifact.FetchStatus.BLOCKED_STORAGE: CodalReport.Status.BLOCKED_STORAGE,
    CodalArtifact.FetchStatus.FAILED: CodalReport.Status.FAILED,
}


def _artifact_sources(announcement):
    """The documents worth downloading for one filing.

    `Attachment.aspx` is an HTML index of links, not a document: fetching it
    produced 83,164 "rejected" artifacts and nothing usable. Its link stays on
    the announcement. An attachment link that points straight at a file is
    still a document and is kept. Excel/PDF that codal.ir says do not exist
    are skipped (`has_* is False`; None means unknown, as on BrsApi-era rows).
    """
    attachment = announcement.link_attachment
    if re.search(r"attachment\.aspx", attachment or "", re.I):
        attachment = ""
    return [
        (kind, link) for kind, link, exists in (
            (CodalArtifact.Kind.EXCEL, announcement.link_excel, announcement.has_excel),
            (CodalArtifact.Kind.HTML, announcement.link, True),
            (CodalArtifact.Kind.PDF, announcement.link_pdf, announcement.has_pdf),
            (CodalArtifact.Kind.ATTACHMENT, attachment, announcement.has_attachment),
        )
        if link and exists is not False
    ]


def _fetch_artifact(report, kind, source_url):
    """`(artifact, bytes)`; bytes are None when nothing usable was obtained.

    Stored bytes are reused, so a re-parse reads MinIO and never the origin.
    """
    artifact, _ = CodalArtifact.objects.get_or_create(
        report=report, kind=kind, source_url=_absolute_url(source_url)
    )
    try:
        if artifact.fetch_status == CodalArtifact.FetchStatus.STORED and artifact.s3_key:
            content = load_artifact(artifact)
            if not is_origin_notice(content):
                return artifact, content
            # Codal's CAPTCHA or error page, archived as the filing before either
            # was recognised: ask again for the real document.
        if artifact.fetch_status == CodalArtifact.FetchStatus.REJECTED:
            # Failed its own content check -- a property of the document.
            # A re-parse must not fetch 83k rejected attachments again.
            return artifact, None
        if artifact.s3_key:
            claim_refetch()
        # No quota reservation. These bytes come from codal.ir, not from the
        # metered provider -- charging them to the BrsApi archive budget spent
        # ~1,000 requests/day of somebody else's allowance and, on a day when
        # the budget ran out, stopped document extraction for a reason that
        # had nothing to do with documents.
        _final_url, content_type, content = download_artifact(artifact.source_url, kind)
        key, checksum = store_artifact(content, content_type, kind)
        artifact.s3_key = key
        artifact.checksum_sha256 = checksum
        artifact.content_type = content_type
        artifact.size_bytes = len(content)
        artifact.fetch_status = CodalArtifact.FetchStatus.STORED
        artifact.error_code = ""
        artifact.save()
        return artifact, content
    except CodalArtifactRejected as exc:
        artifact.fetch_status = CodalArtifact.FetchStatus.REJECTED
        artifact.error_code = str(exc)[:64]
    except CodalBlockedNetwork as exc:
        artifact.fetch_status = CodalArtifact.FetchStatus.BLOCKED_NETWORK
        artifact.error_code = str(exc)[:64]
    except CodalBlockedStorage as exc:
        artifact.fetch_status = CodalArtifact.FetchStatus.BLOCKED_STORAGE
        artifact.error_code = str(exc)[:64]
    except Exception as exc:
        # Anything unforeseen (a malformed header, a zlib error) used to
        # escape the whole loop and leave this row claiming "pending" --
        # the database said the artifact was never attempted when it had
        # been.
        artifact.fetch_status = CodalArtifact.FetchStatus.FAILED
        artifact.error_code = type(exc).__name__[:64]
    artifact.save(update_fields=["fetch_status", "error_code"])
    return artifact, None


def _read_statement(report, announcement, downloaded):
    """`({artifact: facts}, blocked_status, tab_pages)` from the filing's tabs.

    An audited filing opens on the auditor's opinion, which holds no figures:
    61% of stored statement pages were that tab. The page's own tab list names
    the income and balance sheets, which are fetched (once; then archived) and
    read with the template-independent parser.
    """
    arguments = {
        "symbol": announcement.symbol, "company_name": announcement.company_name,
        "title": announcement.title, "period_end": report.period_end,
        "is_consolidated": report.is_consolidated, "is_audited": report.is_audited,
    }
    main_url = _absolute_url(announcement.link)
    pages = [(artifact, content) for kind, artifact, content in downloaded
             if kind in (CodalArtifact.Kind.HTML, CodalArtifact.Kind.EXCEL) and looks_like_html(content)]
    found, kinds = {}, set()
    for artifact, content in pages:
        # Every reading is kept, not just the first per family: two certified
        # pages that disagree are what Explore's conflicting-readings guard is
        # for, and dropping one would publish the other unchallenged.
        facts = parse_statement(content, **arguments)
        if facts:
            found[artifact] = facts
            # Only a certified sheet makes its advertised tab unnecessary.
            kinds |= {fact["fact_code"].split(".")[0] for fact in facts
                      if fact["verification_status"] == CodalVerification.RECONCILED}
    page = next((content for artifact, content in pages if artifact.source_url == main_url), None)
    if page is None:
        # The tab list lives on the main page. If it is only temporarily
        # unavailable, finishing on a fallback would stamp the report and the
        # tabs would never be looked for: stay retryable instead.
        main = report.artifacts.filter(source_url=main_url).values_list("fetch_status", flat=True).first()
        return found, _RETRYABLE_FETCH.get(main), []
    if report.is_consolidated not in (True, False):
        return found, None, []
    blocked, tabs = None, []
    for kind, url in statement_sheet_urls(page, main_url, is_consolidated=report.is_consolidated).items():
        if kind in kinds:
            continue
        artifact, content = _fetch_artifact(report, CodalArtifact.Kind.HTML, url)
        if content is None:
            if artifact.fetch_status in _RETRYABLE_FETCH:
                blocked = blocked or _RETRYABLE_FETCH[artifact.fetch_status]
            continue
        tabs.append(content)
        facts = parse_statement(content, **arguments)
        if facts:
            found[artifact] = facts
    return found, blocked, tabs


def _usable(kind, content):
    """Whether a downloaded artifact parses to anything at all."""
    try:
        parsed = parse_artifact(kind, content)
    except Exception:
        return False
    return bool(parsed.tables or parsed.sections or parsed.text)


def _artifact_states(report):
    """Per-artifact outcome, compact enough for one ledger line."""
    return {
        artifact.kind: artifact.error_code or artifact.fetch_status
        for artifact in report.artifacts.all()
    }


def _find_revision(report):
    if not report.is_correction or not report.period_end or not report.announcement.date_publish:
        return None
    published = report.announcement
    earlier = Q(announcement__date_publish__lt=published.date_publish)
    if published.time_publish:
        earlier |= Q(
            announcement__date_publish=published.date_publish,
            announcement__time_publish__lt=published.time_publish,
        )
    return (
        CodalReport.objects.filter(
            announcement__symbol=published.symbol,
            report_type=report.report_type,
            period_end=report.period_end,
            is_consolidated=report.is_consolidated,
        )
        .filter(earlier)
        .exclude(pk=report.pk)
        .order_by("-announcement__date_publish", "-announcement__time_publish", "-pk")
        .first()
    )


def _persist_parsed(report, artifact, parsed):
    # Old extractions remain evidence, including the legacy tables and facts.
    # A new parser version creates a new run; retrying the same exact bytes and
    # version reuses that run instead of replacing its facts.
    # Measured against earlier runs of this pipeline only. The legacy v2 facts
    # (`report.facts`, 1.56M rows nothing reads) are mostly a disclosure date per
    # filing; counting them blocked every re-extraction under a newer parser.
    # Per artifact: a statement filing's facts live on its tab artifacts, so a
    # report-wide check let one tab's facts block persisting another (or the
    # opinion page's own empty run), leaving the report stamped and stuck.
    if not parsed.facts and report.extractions.filter(artifact=artifact, fact_count__gt=0).exists():
        raise CodalExtractionRegressed(
            "parse produced 0 facts despite an earlier extraction"
        )
    with transaction.atomic():
        extraction, created = CodalExtraction.objects.get_or_create(
            report=report, artifact=artifact,
            checksum_sha256=artifact.checksum_sha256,
            parser_version=report.parser_version,
            defaults={
                "table_count": len(parsed.tables),
                "section_count": len(parsed.sections),
                "fact_count": len(parsed.facts),
            },
        )
        if not created:
            return extraction
        _max_dec = Decimal("1e26")
        reconciled_total = reconcile_monthly_sales(parsed.facts) if report.category == 3 else None
        candidates = []
        for fact in parsed.facts:
            num_val = fact.get("numeric_value")
            if num_val is not None:
                try:
                    if abs(Decimal(str(num_val))) >= _max_dec:
                        num_val = None
                except (InvalidOperation, TypeError):
                    num_val = None
            candidates.append(CodalCandidateFact(
                extraction=extraction,
                fact_code=fact["fact_code"],
                raw_value=fact["raw_value"],
                numeric_value=num_val,
                unit=fact.get("unit", ""),
                currency=fact.get("currency", ""),
                period_start=fact.get("period_start", ""),
                period_end=fact.get("period_end", ""),
                dimensions=fact.get("dimensions", {}),
                source_coordinates=fact["source_coordinates"],
                verification_status=(
                    CodalVerification.RECONCILED if fact is reconciled_total or fact.get("verification_status") == CodalVerification.RECONCILED
                    else CodalVerification.EXTRACTED
                ),
            ))
        CodalCandidateFact.objects.bulk_create(candidates, batch_size=1000)
        return extraction


def extract_report(announcement_id):
    """Extract one filing; requeue it if its documents changed while it ran.

    A re-crawl that replaces a link mid-extraction marks the report FAILED, and
    this run's terminal status then overwrote that mark -- the next crawl saw
    the link already stored and the new document was never fetched.
    """
    from .models import CodalAnnouncement

    links = ("link", "link_pdf", "link_excel", "link_attachment", "title")
    before = CodalAnnouncement.objects.filter(pk=announcement_id).values(*links).first()
    report, result = _extract_report(announcement_id)
    after = CodalAnnouncement.objects.filter(pk=announcement_id).values(*links).first()
    if before is not None and after != before:
        CodalReport.objects.filter(pk=report.pk).update(
            status=CodalReport.Status.FAILED, error_code="new_document_listed",
        )
        report.refresh_from_db()
    return report, result


def _extract_report(announcement_id):
    from .models import CodalAnnouncement

    announcement = CodalAnnouncement.objects.get(pk=announcement_id)
    report, _ = CodalReport.objects.get_or_create(announcement=announcement)

    from django.conf import settings

    initial = classify_announcement(announcement)
    for field, value in initial.items():
        setattr(report, field, value)
    report.parser_version = (
        settings.CODAL_STATEMENT_PARSER_VERSION
        if report.category == 2 else settings.CODAL_PARSER_VERSION
    )
    report.status = CodalReport.Status.FETCHING
    report.save()

    downloaded = []
    for kind, source_url in _artifact_sources(announcement):
        if not source_url:
            continue
        if kind == CodalArtifact.Kind.PDF and any(_usable(k, c) for k, _, c in downloaded):
            # A PDF barely compresses; it is the fallback for a filing whose
            # HTML/Excel did not yield a readable document, not a third copy.
            continue
        artifact, content = _fetch_artifact(report, kind, source_url)
        if content is not None:
            downloaded.append((kind, artifact, content))

    if not downloaded:
        statuses = set(report.artifacts.values_list("fetch_status", flat=True))
        if CodalArtifact.FetchStatus.BLOCKED_STORAGE in statuses:
            report.status = CodalReport.Status.BLOCKED_STORAGE
            report.error_code = "no_usable_artifact"
        elif CodalArtifact.FetchStatus.BLOCKED_NETWORK in statuses:
            report.status = CodalReport.Status.BLOCKED_NETWORK
            report.error_code = "no_usable_artifact"
        elif not statuses:
            # No artifact links at all -- nothing a retry could fetch.
            report.status = CodalReport.Status.UNSUPPORTED
            report.error_code = "no_artifact_links"
        elif statuses <= {CodalArtifact.FetchStatus.REJECTED}:
            # Every artifact failed its own content check (bad magic bytes,
            # disallowed host, oversized, zip bomb). That is a property of
            # the document, not the network -- retrying will not change it.
            report.status = CodalReport.Status.UNSUPPORTED
            report.error_code = "all_artifacts_rejected"
        else:
            report.status = CodalReport.Status.FAILED
            report.error_code = "no_usable_artifact"
        report.save(update_fields=["status", "error_code", "updated_at"])
        return report, {
            "error_code": report.error_code,
            "artifacts": _artifact_states(report),
        }

    statement, blocked, tabs = {}, None, []
    if report.category == 2:
        statement, blocked, tabs = _read_statement(report, announcement, downloaded)
    certified = any(fact["verification_status"] == CodalVerification.RECONCILED
                    for facts in statement.values() for fact in facts)

    parsed = None
    chosen = None
    parse_errors = []
    # The page that carried certified statement figures is the filing's
    # evidence; a generic Excel export must not be chosen ahead of it.
    for kind, artifact, content in sorted(downloaded, key=lambda item: item[1] not in statement):
        try:
            candidate = parse_artifact(kind, content)
        except Exception as exc:
            parse_errors.append(type(exc).__name__)
            continue
        if candidate.tables or candidate.sections or candidate.text:
            parsed, chosen = candidate, artifact
            break
    if parsed is None and statement:
        # A script-rendered page has no visible table or text; its statement
        # figures came from `var datasource` all the same.
        chosen = next(iter(statement))
        parsed = ParsedDocument()
    abstain = ""
    if report.category == 2 and not certified:
        # Codal's "Excel" is usually the same HTML page; a real workbook has
        # no datasource block to name a reason from.
        # The tabs hold the figures, so the reason comes from them when there are
        # any: the opinion page they sit behind never has a datasource.
        page = next(iter(tabs), None) or next(
            (content for kind, _, content in downloaded
             if kind != CodalArtifact.Kind.PDF and looks_like_html(content)), None)
        abstain = (
            statement_abstain_reason(page, title=announcement.title, extracted=bool(statement))
            if page is not None else "excel_workbook"
        )
    if parsed is None and blocked:
        # The statement page itself was not fetched: an unreadable fallback says
        # nothing about the template, so retry rather than call it unsupported.
        report.status = blocked
        report.quality = CodalReport.Quality.REVIEW
        report.error_code = "statement_tab_unfetched"
        report.save(update_fields=["status", "quality", "error_code", "updated_at"])
        return report, {"error_code": report.error_code, "parse_errors": parse_errors}
    if parsed is None:
        # Downloaded fine, but nothing usable came out of any of them --
        # a template problem, not a network one. Not retried.
        report.status = CodalReport.Status.UNSUPPORTED
        report.error_code = f"statement:{abstain}"[:64] if abstain else "unparseable_template"
        report.save(update_fields=["status", "error_code", "updated_at"])
        return report, {"error_code": report.error_code, "parse_errors": parse_errors}

    metadata = classify_announcement(announcement, parsed.text)
    for field, value in metadata.items():
        setattr(report, field, value)
    if report.is_audited is None:
        # The title did not say; the statement data does (`isAudited`).
        audited = {fact["dimensions"].get("audited") for facts in statement.values() for fact in facts}
        if len(audited) == 1 and isinstance(next(iter(audited)), bool):
            report.is_audited = audited.pop()
    extract_typed_facts(parsed, report.category, report.period_end)
    parsed.facts.extend(statement.pop(chosen, []))
    reconciled = certified or category_reconciles(parsed, report.category)
    try:
        _persist_parsed(report, chosen, parsed)
        for artifact, facts in statement.items():
            _persist_parsed(report, artifact, ParsedDocument(facts=facts))
    except CodalExtractionRegressed:
        report.status = CodalReport.Status.NEEDS_REVIEW
        report.quality = CodalReport.Quality.REVIEW
        report.verification_status = CodalVerification.QUARANTINED
        report.error_code = "extraction_regressed"
        report.save(update_fields=[
            "status", "quality", "verification_status", "error_code", "updated_at",
        ])
        return report, {"error_code": report.error_code, "artifacts": _artifact_states(report)}
    report.revision_of = _find_revision(report)
    if not report.category:
        report.status = CodalReport.Status.UNSUPPORTED
        report.quality = CodalReport.Quality.REVIEW
        report.error_code = "unknown_category"
    elif blocked:
        # A statement tab could not be fetched: what was read is kept, and the
        # retry path runs the filing again once the origin answers.
        report.status = blocked
        report.quality = CodalReport.Quality.REVIEW
        report.error_code = "statement_tab_unfetched"
    elif report.category == 2 and not certified:
        # Generic keyword facts can reconcile a statement the strict parser
        # refused. Keep the parser's reason: it is what sorts the older-template
        # backlog, and a keyword match is not a verified statement.
        report.status = CodalReport.Status.NEEDS_REVIEW
        report.quality = CodalReport.Quality.REVIEW
        report.error_code = f"statement:{abstain}"[:64]
    elif not reconciled:
        report.status = CodalReport.Status.NEEDS_REVIEW
        report.quality = CodalReport.Quality.REVIEW
        report.error_code = f"no_typed_facts:category={report.category}"
    else:
        report.status = CodalReport.Status.PARSED
        report.quality = CodalReport.Quality.DEGRADED
        report.error_code = ""
    report.verification_status = CodalVerification.EXTRACTED
    report.extracted_at = timezone.now()
    report.save()
    # Report category/audit flags are interpretations. Never write them over
    # the announcement's source fields: a subsequent classifier would treat an
    # inferred category as a provider-confirmed fact.
    return report, {
        "artifact_count": len(downloaded),
        "parsed_from": chosen.kind if chosen else "",
        "artifacts": _artifact_states(report),
        "table_count": len(parsed.tables),
        "section_count": len(parsed.sections),
        "fact_count": len(parsed.facts),
    }
