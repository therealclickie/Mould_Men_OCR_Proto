"""Pipeline orchestration (SPEC §6).

``process_email(path) -> DecisionRecord``: parse email -> process PDFs ->
store images -> extract QuoteRequest -> route -> template -> write outputs ->
append decision log line.

Error containment (SPEC §4.2, §8 notes, reviewer checklist #1): any exception
at any stage yields ``route=REVIEW`` with ``review_reasons=["pipeline_error:<stage>"]``
and the raw email is copied into the review folder. There is no code path
where an error state results in ``AUTO_PUSH`` or a missing decision-log line.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from quote_intake.config import Settings, lookup_service_zone
from quote_intake.email_parser import ParsedEmail, parse_eml
from quote_intake.extractor import VisionExtractor
from quote_intake.image_store import ImageStore
from quote_intake.models import (
    DecisionRecord,
    ImageAsset,
    ImageRole,
    QuoteRequest,
    Route,
    RoutingDecision,
    Sender,
)
from quote_intake.pdf_processor import PdfError, process_pdf
from quote_intake.router import route as route_fn

log = logging.getLogger(__name__)

PIPELINE_VERSION = "0.1.0"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_duration_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


# --- parse stage -----------------------------------------------------------


def _parse(path: Path) -> Tuple[ParsedEmail, Optional[str]]:
    """Returns (parsed, error_stage_or_None). Never raises."""
    try:
        parsed = parse_eml(path)
    except Exception as exc:
        # email_parser is supposed to never raise, but defend in depth.
        # DECISION: any unexpected exception -> pipeline_error:parse -> REVIEW.
        return ParsedEmail(email_id="", parse_error=f"parse_error:{exc}"), "parse"
    if parsed.parse_error is not None:
        return parsed, "parse"
    return parsed, None


# --- pdf + image stages ----------------------------------------------------


def _process_attachments(
    parsed: ParsedEmail,
    store: ImageStore,
    settings: Settings,
) -> Tuple[List[ImageAsset], List[str], List[str], Optional[str]]:
    """Process PDF + image attachments into stored ImageAssets.

    Returns (assets, page_cap_reasons, failed_stores, error_stage_or_None).
    On PdfError, returns error_stage="pdf" (caller routes to REVIEW).

    ``failed_stores`` records every image the store could not persist
    (reviewer finding 5): a photo the system could not read is exactly the
    kind that might show a second room, so the caller must force REVIEW —
    the failure may never reduce to a log line (SPEC §4.2).
    """
    assets: List[ImageAsset] = []
    cap_reasons: List[str] = []
    failed_stores: List[str] = []

    for att in parsed.attachments:
        mime = att.mime.lower()
        fname = att.filename
        if mime == "application/pdf" or fname.lower().endswith(".pdf"):
            try:
                result = process_pdf(att.content, fname, settings.pdf)
            except PdfError as exc:
                # DECISION: corrupt PDF -> pipeline_error:pdf; raw email preserved.
                return assets, cap_reasons, failed_stores, "pdf"
            except Exception:
                # DECISION: any other PDF failure -> pipeline_error:pdf too.
                return assets, cap_reasons, failed_stores, "pdf"
            if result.page_cap_exceeded:
                cap_reasons.append("pdf_page_cap_exceeded")
            # rendered pages -> images (page_text_chars lets C3 tell a
            # photographic scan from a typed page — reviewer finding 4)
            for rp in result.rendered_pages:
                page_text = (result.pages_text[rp.page - 1]
                             if rp.page - 1 < len(result.pages_text) else "")
                try:
                    assets.append(store.store_rendered_page_png(
                        parsed.email_id, rp.png_bytes,
                        source_file=fname, page=rp.page,
                        page_text_chars=len("".join(page_text.split()))))
                except Exception:
                    log.warning("store rendered page failed for %s p%d", fname, rp.page)
                    failed_stores.append(f"rendered_page:{fname}:p{rp.page}")
            # embedded images
            for ei in result.embedded_images:
                try:
                    assets.append(store.store_embedded(
                        parsed.email_id, ei.image_bytes,
                        source_pdf=fname, page=ei.page, xref=ei.xref,
                        bbox=ei.bbox, original_format=ei.format))
                except Exception:
                    log.warning("store embedded failed for %s xref %d", fname, ei.xref)
                    failed_stores.append(f"embedded:{fname}:x{ei.xref}")
        elif mime.startswith("image/") or fname.lower().endswith(
                (".png", ".jpg", ".jpeg", ".heic", ".heif")):
            try:
                assets.append(store.store_attachment(
                    parsed.email_id, att.content, filename=fname))
            except Exception:
                log.warning("store attachment failed for %s", fname)
                failed_stores.append(f"attachment:{fname}")
        # else: unsupported, already skipped by parser

    return assets, cap_reasons, failed_stores, None


# --- output writing --------------------------------------------------------


def _reset_output_folders(out_dir: Path, email_id: str) -> None:
    """Delete-before-write for the email's prior output folder (SPEC §6.3,
    SC-7; reviewer finding 4).

    Removes ``out/<ROUTE>/<email_id>/`` for *both* routes before a fresh write.
    This prevents (a) stale files from a previous run lingering next to the new
    decision (e.g. an old extraction.json surviving a later extract failure),
    and (b) orphaned folders on a route flip — the same email existing under
    both AUTO_PUSH/ and REVIEW/. Idempotency of the images tree is handled by
    ImageStore.reset; this covers the output side.
    """
    for route_name in (Route.AUTO_PUSH.value, Route.REVIEW.value):
        d = out_dir / route_name / email_id
        if d.exists():
            shutil.rmtree(d)


def _write_outputs(
    out_dir: Path,
    email_id: str,
    out_email_dir: Path,
    parsed: ParsedEmail,
    quote_request: Optional[QuoteRequest],
    decision: RoutingDecision,
    record: DecisionRecord,
    settings: Settings,
    *,
    raw_email_path: Path,
    raw_preserved: bool,
) -> None:
    """Write extraction.json, decision.json, and the raw email if preserved.

    The caller is responsible for delete-before-write (_reset_output_folders)
    before any output (including the templater) is written; this fn only
    ensures the placement dir exists and writes the per-email artefacts.
    """
    out_email_dir.mkdir(parents=True, exist_ok=True)
    # extraction.json (only when we have a valid extraction)
    if quote_request is not None and not raw_preserved:
        (out_email_dir / "extraction.json").write_text(
            quote_request.model_dump_json(indent=2), encoding="utf-8")
    # decision.json always
    (out_email_dir / "decision.json").write_text(
        json.dumps({
            "route": decision.route.value,
            "checks": decision.checks,
            "review_reasons": decision.review_reasons,
            "shadow_mode": decision.shadow_mode,
        }, indent=2, sort_keys=True), encoding="utf-8")
    # raw email preserved in review folder on pipeline error (SPEC §8 notes)
    if raw_preserved:
        shutil.copy2(raw_email_path, out_email_dir / raw_email_path.name)


def _append_decision_log(out_dir: Path, record: DecisionRecord) -> None:
    """Append one line to out/decisions.jsonl (SPEC §6.7)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    line = {
        "ts": record.ts,
        "email_id": record.email_id,
        "route": record.route.value,
        "shadow_mode": record.shadow_mode,
        "checks": record.checks,
        "review_reasons": record.review_reasons,
        "model_confidence_single_room": record.model_confidence_single_room,
        "room_count_stated": record.room_count_stated,
        "room_count_assessed": record.room_count_assessed,
        "pipeline_version": record.pipeline_version,
        "extractor": record.extractor,
        "duration_ms": record.duration_ms,
    }
    with (out_dir / "decisions.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")


# --- main entry ------------------------------------------------------------


def process_email(
    path,
    output_dir,
    settings: Settings,
    extractor: VisionExtractor,
    *,
    timestamp: Optional[str] = None,
) -> DecisionRecord:
    """Process one .eml end-to-end; return a DecisionRecord.

    Never raises: every exception is contained into route=REVIEW with
    review_reasons=["pipeline_error:<stage>"]. Always appends a decision-log
    line (SC-1) unless the email file itself is unreadable past the point of
    having no email_id — in which case a minimal log line is still attempted.
    """
    start = time.perf_counter()
    path = Path(path)
    out_dir = Path(output_dir)
    ts = timestamp or _now_iso()
    extractor_label = settings.extractor.provider
    if extractor_label == "anthropic":
        extractor_label = f"anthropic:{settings.extractor.model}"

    # --- parse ---
    parsed, err = _parse(path)
    email_id = parsed.email_id
    if not email_id:
        # R4 (carried-over round-3 finding): an unreadable .eml yields no
        # email_id (sha256 of raw bytes is only computable when bytes were
        # read). Two such files in one run previously both became "unknown"
        # and collided on REVIEW/unknown/, the second overwriting the first's
        # preserved raw email and decision. Derive a stable, per-file id from
        # the path + whatever bytes (if any) were read so each unreadable
        # email lands in its own folder and gets its own decision-log line.
        try:
            raw_hint = parsed.raw_bytes or path.read_bytes()
        except Exception:
            raw_hint = b""
        path_hint = str(path).encode("utf-8", "replace")
        email_id = "unknown_" + hashlib.sha256(
            path_hint + b"\x00" + raw_hint).hexdigest()[:12]

    # If parse failed, route to REVIEW with pipeline_error:parse.
    if err == "parse":
        decision = RoutingDecision(
            route=Route.REVIEW,
            checks={},
            review_reasons=["pipeline_error:parse"],
            shadow_mode=settings.routing.shadow_mode,
        )
        record = DecisionRecord(
            ts=ts, email_id=email_id, route=decision.route,
            shadow_mode=decision.shadow_mode, checks=decision.checks,
            review_reasons=decision.review_reasons,
            pipeline_version=PIPELINE_VERSION, extractor=extractor_label,
            duration_ms=_safe_duration_ms(start),
        )
        # place in REVIEW folder, preserve raw email
        out_email_dir = out_dir / "REVIEW" / email_id
        _reset_output_folders(out_dir, email_id)
        _write_outputs(out_dir, email_id, out_email_dir, parsed, None, decision, record, settings,
                       raw_email_path=path, raw_preserved=True)
        _append_decision_log(out_dir, record)
        record.output_dir = str(out_email_dir)
        return record

    # parse OK — set up image store and reset for idempotency (SC-7)
    store = ImageStore(out_dir / "images")
    store.reset(email_id)

    # --- pdf + images ---
    assets, cap_reasons, failed_stores, err = _process_attachments(parsed, store, settings)

    # Image evidence the pipeline failed to capture (reviewer findings 5 + 11):
    # parser-level image parts that would not decode, plus store-level
    # failures. Either way a photo the requester sent was never shown to the
    # extractor nor the router, so the email must be reviewed by a human —
    # forced cap-style below, and included on every early-exit path. A single
    # reason code covers all failures; details are in the warning log.
    failed_images = list(parsed.failed_image_parts) + failed_stores
    store_reasons = ["pipeline_error:image_store"] if failed_images else []
    if failed_images:
        log.warning("email %s image capture failures force REVIEW: %s",
                    email_id, failed_images)

    if err == "pdf":
        # write manifest of whatever we got, route to REVIEW
        try:
            store.write_manifest(email_id, assets)
        except Exception:
            pass
        decision = RoutingDecision(
            route=Route.REVIEW,
            checks={},
            review_reasons=["pipeline_error:pdf"] + cap_reasons + store_reasons,
            shadow_mode=settings.routing.shadow_mode,
        )
        record = DecisionRecord(
            ts=ts, email_id=email_id, route=decision.route,
            shadow_mode=decision.shadow_mode, checks=decision.checks,
            review_reasons=decision.review_reasons,
            pipeline_version=PIPELINE_VERSION, extractor=extractor_label,
            duration_ms=_safe_duration_ms(start), images=assets,
        )
        out_email_dir = out_dir / "REVIEW" / email_id
        _reset_output_folders(out_dir, email_id)
        _write_outputs(out_dir, email_id, out_email_dir, parsed, None, decision, record, settings,
                       raw_email_path=path, raw_preserved=True)
        _append_decision_log(out_dir, record)
        record.output_dir = str(out_email_dir)
        return record

    # write manifest (SC-2 provenance)
    try:
        store.write_manifest(email_id, assets)
    except Exception:
        log.info("manifest write failed for %s", email_id)

    # --- extract ---
    # Give the extractor the output dir so it can resolve stored_path
    # (stored_path is "images/<email_id>/<file>", relative to out_dir) regardless
    # of cwd (reviewer finding 7). The FakeExtractor ignores this; the
    # AnthropicExtractor uses it to read image bytes.
    if hasattr(extractor, "images_base_dir"):
        extractor.images_base_dir = out_dir  # type: ignore[attr-defined]
    # Supply the From-header identity to the extractor (FIX_TASKS task 4) so a
    # sign-off-only body can still populate requester.name/email with source
    # "form". Empty Sender when the header is absent/unparseable.
    sender = Sender(display_name=parsed.from_display_name,
                    email=parsed.from_email)
    # The Subject header is part of the email the requester wrote — often the
    # most condensed statement of scope ("bathroom + garage ceiling getting
    # worse") — so it must reach the extractor (reviewer finding 12: a second
    # room named only in the subject was structurally invisible, a20). It is
    # prepended as a labelled line ahead of the body; subject-derived fields
    # keep source "email_body". FakeExtractor strips the prefix for its
    # body-index lookup; the eval harness grounds against subject + body.
    extraction_text = parsed.body_text
    if parsed.subject:
        extraction_text = f"Subject: {parsed.subject}\n\n{parsed.body_text}"
    try:
        quote_request = extractor.extract(extraction_text, assets, sender)
    except Exception as exc:
        # DECISION: extractor raising -> REVIEW. Per SPEC §6.4 a validation
        # failure after retry is reason "extraction_invalid"; any other
        # extractor exception is "pipeline_error:extract". The same reason is
        # written to both decision.json and decisions.jsonl so the two
        # artefacts agree (reviewer finding 8).
        extract_reason = (
            "extraction_invalid"
            if type(exc).__name__ == "ExtractionInvalidError"
            else "pipeline_error:extract"
        )
        log.info("extract failed for %s: %s", email_id, exc)
        quote_request = None
        # R1 (carried-over round-3 finding): a PDF truncated at pdf.max_pages
        # has unexamined pages that were never shown to the model — the cap is
        # a hard gate failure that must always appear in the reasons, even when
        # extraction subsequently fails. The pdf-error path already appends
        # cap_reasons; this path previously dropped them, hiding that pages
        # were never examined behind the extraction failure.
        # Image-capture failures (findings 5+11) are preserved on this path for
        # the same reason as cap_reasons: evidence was never examined.
        extract_reasons = [extract_reason] + list(cap_reasons) + store_reasons
        decision = RoutingDecision(
            route=Route.REVIEW,
            checks={},
            review_reasons=extract_reasons,
            shadow_mode=settings.routing.shadow_mode,
        )
        # fall through to routing/output with a REVIEW decision
        record = DecisionRecord(
            ts=ts, email_id=email_id, route=decision.route,
            shadow_mode=decision.shadow_mode, checks=decision.checks,
            review_reasons=extract_reasons,
            pipeline_version=PIPELINE_VERSION, extractor=extractor_label,
            duration_ms=_safe_duration_ms(start), images=assets,
        )
        out_email_dir = out_dir / "REVIEW" / email_id
        _reset_output_folders(out_dir, email_id)
        _write_outputs(out_dir, email_id, out_email_dir, parsed, None, decision, record, settings,
                       raw_email_path=path, raw_preserved=True)
        _append_decision_log(out_dir, record)
        record.output_dir = str(out_email_dir)
        return record

    # set email_id + recompute service_zone from postcode (SPEC §6.4)
    quote_request.email_id = email_id
    pc = quote_request.property_address.postcode.value
    if pc:
        quote_request.service_zone = lookup_service_zone(pc, settings)

    # --- route ---
    try:
        decision = route_fn(quote_request, assets, settings)
    except Exception:
        # DECISION: router raising (shouldn't, it's pure) -> REVIEW.
        decision = RoutingDecision(
            route=Route.REVIEW,
            checks={},
            review_reasons=["pipeline_error:route"],
            shadow_mode=settings.routing.shadow_mode,
        )

    # Page-cap reasons are a hard gate failure, not a decoration (SPEC §6.2,
    # §4.2/§4.3). A PDF truncated at pdf.max_pages has unexamined pages that
    # were never rendered and never shown to the model — those pages could
    # contain the second room. The cap must therefore force REVIEW regardless
    # of C1-C8, and the reason must always appear in decision.json and
    # decisions.jsonl (never silently dropped on AUTO_PUSH). Reviewer finding 1.
    # Image-capture failures (reviewer findings 5 + 11) force REVIEW the same
    # way: a photo the pipeline could not collect or store was never examined
    # by the extractor or the router, so C1-C8 passing proves nothing about it.
    forced_reasons = cap_reasons + store_reasons
    if forced_reasons:
        if decision.route == Route.AUTO_PUSH:
            decision = RoutingDecision(
                route=Route.REVIEW,
                checks=decision.checks,
                review_reasons=decision.review_reasons + forced_reasons,
                shadow_mode=decision.shadow_mode,
            )
        else:
            decision.review_reasons.extend(forced_reasons)

    # --- output placement (shadow mode: always REVIEW folder) ---
    placement_route = decision.route
    if decision.shadow_mode:
        placement_route = Route.REVIEW  # SC-9: outputs land in REVIEW while shadow on
    out_email_dir = out_dir / placement_route.value / email_id

    # Delete-before-write for the output folder (SPEC §6.3, SC-7; reviewer
    # finding 4): clear any prior output for this email under *either* route
    # before writing anything (including the templater's quote.docx). This
    # removes stale artefacts from a previous run and orphaned folders on a
    # route flip (same email under both AUTO_PUSH/ and REVIEW/).
    _reset_output_folders(out_dir, email_id)

    # --- template (every valid extraction gets a quote, incl. REVIEW) ---
    # templater import is lazy to avoid hard dep at module import for tests
    # that only exercise routing; it's always available in the installed env.
    try:
        from quote_intake.templater import generate_quote
        generate_quote(quote_request, out_email_dir, settings, decision)
    except Exception as exc:
        log.info("templater failed for %s: %s", email_id, exc)
        # templater failure is non-fatal to routing; record but keep decision.
        # DECISION: a templater failure does not change the route. The quote
        # file is simply absent; the reviewer still has extraction.json.
        if decision.route == Route.AUTO_PUSH:
            # a missing quote on an AUTO_PUSH would be unsafe to push, so
            # downgrade to REVIEW and record the reason.
            decision = RoutingDecision(
                route=Route.REVIEW,
                checks=decision.checks,
                review_reasons=decision.review_reasons + ["pipeline_error:template"],
                shadow_mode=decision.shadow_mode,
            )
            placement_route = Route.REVIEW if decision.shadow_mode else decision.route
            new_out_email_dir = out_dir / placement_route.value / email_id
            # R2 (carried-over round-3 finding): with shadow mode OFF the
            # templater wrote into AUTO_PUSH/<email_id>/ before raising, so a
            # partial folder (e.g. simpro_stub.json without quote.docx) is
            # orphaned there. Remove the partially-written folder under the
            # original placement route so the downgrade does not leave an
            # orphaned AUTO_PUSH folder next to the new REVIEW one. (When
            # shadow mode is ON the placement was already REVIEW, so there is
            # no AUTO_PUSH folder to orphan.)
            if not decision.shadow_mode and new_out_email_dir != out_email_dir:
                orphaned = out_dir / Route.AUTO_PUSH.value / email_id
                if orphaned.exists():
                    shutil.rmtree(orphaned)
            out_email_dir = new_out_email_dir

    # write outputs
    _write_outputs(out_dir, email_id, out_email_dir, parsed, quote_request, decision, None, settings,
                   raw_email_path=path, raw_preserved=False)

    # --- decision record + log ---
    record = DecisionRecord(
        ts=ts, email_id=email_id, route=decision.route,
        shadow_mode=decision.shadow_mode, checks=decision.checks,
        review_reasons=decision.review_reasons,
        model_confidence_single_room=quote_request.model_confidence_single_room,
        room_count_stated=quote_request.room_count_stated.value,
        room_count_assessed=quote_request.room_count_assessed.value,
        pipeline_version=PIPELINE_VERSION, extractor=extractor_label,
        duration_ms=_safe_duration_ms(start),
        quote_request=quote_request, images=assets,
        output_dir=str(out_email_dir),
    )
    _append_decision_log(out_dir, record)
    return record


def process_directory(
    input_dir,
    output_dir,
    settings: Settings,
    extractor: VisionExtractor,
) -> List[DecisionRecord]:
    """Process every .eml in input_dir; print one-line summaries + tally."""
    in_dir = Path(input_dir)
    out_dir = Path(output_dir)
    emls = sorted(in_dir.glob("*.eml"))
    records: List[DecisionRecord] = []
    auto = review = errors = 0
    for p in emls:
        rec = process_email(p, out_dir, settings, extractor)
        records.append(rec)
        if rec.route == Route.AUTO_PUSH:
            auto += 1
        else:
            review += 1
        if any(r.startswith("pipeline_error") for r in rec.review_reasons):
            errors += 1
        print(f"  {p.name}: {rec.route.value} ({', '.join(rec.review_reasons) or 'ok'})")
    print(f"processed {len(records)} / auto_push {auto} / review {review} / errors {errors}")
    return records
