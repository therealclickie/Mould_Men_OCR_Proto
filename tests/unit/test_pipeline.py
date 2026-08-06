"""Pipeline unit tests: error containment + idempotency (SPEC §13.3)."""

import hashlib
import json
from pathlib import Path

import pytest

from quote_intake.config import ExtractorSettings, PdfSettings, Settings, load_settings
from quote_intake.extractor import FakeExtractor
from quote_intake.models import (
    Address,
    Contact,
    ExtractedField,
    ImageAsset,
    ImageRole,
    PhotoAssessment,
    QuoteRequest,
    RequesterType,
    RoomType,
    Route,
    ServiceZone,
    Source,
    Urgency,
)
from quote_intake.pipeline import process_email
from tests.eml_builder import build_eml
from tests.pdf_builder import multi_page_pdf

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "golden"
ADV = Path(__file__).resolve().parents[1] / "fixtures" / "adversarial"


@pytest.fixture
def cfg() -> Settings:
    s = load_settings()
    s.extractor = ExtractorSettings(provider="fake")
    return s


def _eml(directory: Path, name: str) -> Path:
    return directory / name


@pytest.fixture
def fake_extractor() -> FakeExtractor:
    return FakeExtractor.combined(GOLDEN, ADV)


# --- error containment: parse_error ----------------------------------------


class TestParseError:
    def test_malformed_email_routes_review(self, tmp_path, cfg):
        p = tmp_path / "bad.eml"
        p.write_bytes(b"this is garbage \x00\x01 not an email")
        rec = process_email(p, tmp_path / "out", cfg, FakeExtractor({}))
        assert rec.route == Route.REVIEW
        assert "pipeline_error:parse" in rec.review_reasons

    def test_decision_log_line_written(self, tmp_path, cfg):
        p = tmp_path / "bad.eml"
        p.write_bytes(b"garbage\x00")
        process_email(p, tmp_path / "out", cfg, FakeExtractor({}))
        log = (tmp_path / "out" / "decisions.jsonl").read_text()
        assert "pipeline_error:parse" in log
        assert '"route": "REVIEW"' in log

    def test_raw_email_preserved_in_review(self, tmp_path, cfg):
        p = tmp_path / "weird.eml"
        p.write_bytes(b"garbage\x00\x01")
        rec = process_email(p, tmp_path / "out", cfg, FakeExtractor({}))
        # raw .eml copied into review folder
        assert (Path(rec.output_dir) / "weird.eml").exists()


# --- error containment: corrupt PDF (A08) ----------------------------------


class TestCorruptPdf:
    def test_corrupt_pdf_routes_review(self, tmp_path, cfg, fake_extractor):
        a08 = _eml(ADV, "a08_corrupt_pdf.eml")
        assert a08.exists()
        rec = process_email(a08, tmp_path / "out", cfg, fake_extractor)
        assert rec.route == Route.REVIEW
        assert "pipeline_error:pdf" in rec.review_reasons
        # raw email preserved
        assert (Path(rec.output_dir) / "a08_corrupt_pdf.eml").exists()


# --- error containment: raising extractor -----------------------------------


class TestRaisingExtractor:
    def test_raising_extractor_routes_review(self, tmp_path, cfg):
        # use a golden fixture so parse + pdf succeed, then extractor raises
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        assert g01.exists()

        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("model exploded")

        rec = process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        assert rec.route == Route.REVIEW
        assert "pipeline_error:extract" in rec.review_reasons
        # raw email preserved on extract failure
        assert (Path(rec.output_dir) / "g01_clean_bathroom_owner.eml").exists()

    def test_raising_extractor_still_logs(self, tmp_path, cfg):
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("boom")

        process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        log = (tmp_path / "out" / "decisions.jsonl").read_text()
        assert "pipeline_error:extract" in log


# --- extract-failure reason codes (reviewer finding 8) --------------------


class ExtractionInvalidError(Exception):
    """Mirrors quote_intake.anthropic_extractor.ExtractionInvalidError by name
    so the pipeline's type-name check routes it to extraction_invalid."""


class TestExtractFailureReasonCodes:
    def test_validation_failure_emits_extraction_invalid(self, tmp_path, cfg):
        """SPEC §6.4: a validation failure after retry -> extraction_invalid,
        not the generic pipeline_error:extract (reviewer finding 8)."""
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        class InvalidExtractor:
            def extract(self, body_text, images, sender=None):
                raise ExtractionInvalidError("schema mismatch")

        rec = process_email(g01, tmp_path / "out", cfg, InvalidExtractor())
        assert rec.route == Route.REVIEW
        assert "extraction_invalid" in rec.review_reasons
        assert "pipeline_error:extract" not in rec.review_reasons

    def test_other_exception_emits_pipeline_error_extract(self, tmp_path, cfg):
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("network down")

        rec = process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        assert rec.route == Route.REVIEW
        assert "pipeline_error:extract" in rec.review_reasons

    def test_decision_json_and_log_line_agree(self, tmp_path, cfg):
        """decision.json and decisions.jsonl must carry the same reason for the
        same decision (reviewer finding 8: they previously disagreed)."""
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        class InvalidExtractor:
            def extract(self, body_text, images, sender=None):
                raise ExtractionInvalidError("bad")

        rec = process_email(g01, tmp_path / "out", cfg, InvalidExtractor())
        decision = json.loads((Path(rec.output_dir) / "decision.json").read_text())
        log_line = (tmp_path / "out" / "decisions.jsonl").read_text().strip().splitlines()[-1]
        log_reasons = json.loads(log_line)["review_reasons"]
        assert decision["review_reasons"] == log_reasons == ["extraction_invalid"]


# --- safety: no error -> AUTO_PUSH -----------------------------------------


class TestNoErrorAutoPush:
    def test_error_never_auto_push(self, tmp_path, cfg, fake_extractor):
        """Every pipeline_error record must be REVIEW, never AUTO_PUSH."""
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        # inject a corrupt PDF by swapping the attachment... simpler: use a08
        a08 = _eml(ADV, "a08_corrupt_pdf.eml")
        rec = process_email(a08, tmp_path / "out", cfg, fake_extractor)
        assert rec.route != Route.AUTO_PUSH


# --- image capture failures force REVIEW (reviewer findings 5 + 11) --------


class TestImageCaptureFailureForcesReview:
    """A photo the pipeline could not collect (parser) or store must force
    REVIEW with reason pipeline_error:image_store — a contained exception can
    never yield AUTO_PUSH (SPEC §4.2; reviewer findings 5 + 11; fixture a18)."""

    def test_a18_unreadable_attachment_forces_review(self, tmp_path, cfg,
                                                     fake_extractor):
        """a18: second photo is a truncated JPEG the store cannot decode. The
        remaining evidence passes C1-C8, but the unreadable photo could show a
        second room, so the route must be REVIEW."""
        a18 = _eml(ADV, "a18_unreadable_second_photo.eml")
        rec = process_email(a18, tmp_path / "out", cfg, fake_extractor)
        assert rec.route == Route.REVIEW
        assert "pipeline_error:image_store" in rec.review_reasons
        # the reason lands in decision.json and the decision log too
        decision = json.loads((Path(rec.output_dir) / "decision.json").read_text())
        assert "pipeline_error:image_store" in decision["review_reasons"]
        log_line = (tmp_path / "out" / "decisions.jsonl").read_text().strip()
        assert "pipeline_error:image_store" in log_line

    def test_store_failure_overrides_passing_extraction(self, tmp_path,
                                                        monkeypatch):
        """Force the store itself to fail on one attachment of an otherwise
        AUTO_PUSH-clean email; the route must flip to REVIEW."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        raw = g01.read_bytes()
        email_id = hashlib.sha256(raw).hexdigest()[:16]
        fake = FakeExtractor({email_id: _passing_quote_request(email_id)})

        from quote_intake.image_store import ImageStore
        real_store = ImageStore.store_attachment
        calls = {"n": 0}

        def flaky_store(self, email_id, raw_bytes, *, filename):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk hiccup")
            return real_store(self, email_id, raw_bytes, filename=filename)

        monkeypatch.setattr(ImageStore, "store_attachment", flaky_store)
        rec = process_email(g01, tmp_path / "out", cfg, fake)
        assert rec.route == Route.REVIEW
        assert "pipeline_error:image_store" in rec.review_reasons

    def test_parser_level_collection_failure_forces_review(self, tmp_path,
                                                           monkeypatch):
        """An image part the parser records as failed (finding 11's
        failed_image_parts) must force REVIEW even when everything that *was*
        collected passes C1-C8."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        raw = g01.read_bytes()
        email_id = hashlib.sha256(raw).hexdigest()[:16]
        fake = FakeExtractor({email_id: _passing_quote_request(email_id)})

        import quote_intake.pipeline as pipeline_mod
        real_parse = pipeline_mod.parse_eml

        def parse_with_failure(path):
            parsed = real_parse(path)
            parsed.failed_image_parts.append("inline_image_2.jpg")
            return parsed

        monkeypatch.setattr(pipeline_mod, "parse_eml", parse_with_failure)
        rec = process_email(g01, tmp_path / "out", cfg, fake)
        assert rec.route == Route.REVIEW
        assert "pipeline_error:image_store" in rec.review_reasons

    def test_store_failure_reason_kept_when_extraction_also_fails(self,
                                                                  tmp_path,
                                                                  monkeypatch):
        """Mirrors R1 for image-store failures: the reason must survive a
        subsequent extraction failure."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        from quote_intake.image_store import ImageStore

        def always_fail(self, email_id, raw_bytes, *, filename):
            raise OSError("disk gone")

        monkeypatch.setattr(ImageStore, "store_attachment", always_fail)

        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("model exploded")

        rec = process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        assert rec.route == Route.REVIEW
        assert "pipeline_error:extract" in rec.review_reasons
        assert "pipeline_error:image_store" in rec.review_reasons


# --- Subject reaches the extractor (reviewer finding 12) --------------------


class TestSubjectReachesExtractor:
    """The Subject header must be part of the extraction input — a second
    room named only in the subject was structurally invisible to every
    extractor (reviewer finding 12; fixture a20)."""

    def test_subject_prepended_to_extraction_text(self, tmp_path, cfg):
        # a20's subject names the garage; its body claims a single room.
        a20 = _eml(ADV, "a20_subject_only_second_room.eml")
        seen = {}

        class SpyExtractor:
            def extract(self, body_text, images, sender=None):
                seen["text"] = body_text
                raise RuntimeError("spy stops the pipeline here")

        process_email(a20, tmp_path / "out", cfg, SpyExtractor())
        assert seen["text"].startswith("Subject: ")
        assert "garage" in seen["text"], (
            "subject-only evidence never reached the extractor (finding 12)")

    def test_no_subject_leaves_body_untouched(self, tmp_path, cfg):
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["From"] = "a@b.com"  # no Subject header
        msg.set_content("plain body only")
        p = tmp_path / "nosubject.eml"
        p.write_bytes(bytes(msg))
        seen = {}

        class SpyExtractor:
            def extract(self, body_text, images, sender=None):
                seen["text"] = body_text
                raise RuntimeError("stop")

        process_email(p, tmp_path / "out", cfg, SpyExtractor())
        assert not seen["text"].startswith("Subject:")
        assert "plain body only" in seen["text"]


# --- page-cap forces REVIEW (reviewer finding 1) ---------------------------


def _passing_quote_request(email_id: str) -> QuoteRequest:
    """An extraction that would pass every C1-C8 check on its own.

    Includes three mould-visible bathroom photo_assessments; the FakeExtractor
    grounds the placeholder hashes against the actually-stored images
    positionally, so C3's grounding *and* coverage checks (reviewer finding 3:
    every image given to the extractor must be assessed) pass for emails
    storing up to three images (g01 stores three).
    """
    ef = ExtractedField
    return QuoteRequest(
        email_id=email_id,
        requester_type=ef(value=RequesterType.OWNER, source=Source.EMAIL_BODY,
                          evidence="I'm the owner"),
        requester=Contact(
            name=ef(value="Jane Smith", source=Source.EMAIL_BODY, evidence="Jane Smith"),
            phone=ef(value="0412 345 678", source=Source.EMAIL_BODY,
                     evidence="0412 345 678"),
            email=ef(value="jane@x.com.au", source=Source.EMAIL_BODY,
                     evidence="jane@x.com.au"),
        ),
        property_address=Address(
            street=ef(value="12 Main St", source=Source.EMAIL_BODY, evidence="12 Main St"),
            suburb=ef(value="Toowong", source=Source.EMAIL_BODY, evidence="Toowong"),
            state=ef(value="QLD", source=Source.EMAIL_BODY, evidence="QLD"),
            postcode=ef(value="4066", source=Source.EMAIL_BODY, evidence="4066"),
        ),
        service_zone=ServiceZone.SEQ,
        rooms_claimed=[ef(value=RoomType.BATHROOM, source=Source.EMAIL_BODY,
                          evidence="bathroom")],
        room_count_stated=ef(value=1, source=Source.EMAIL_BODY, evidence="one bathroom"),
        photo_assessment=[
            PhotoAssessment(
                image_hash=f"h{i}",
                room_type_guess=ef(value=RoomType.BATHROOM, source=Source.PHOTO,
                                   evidence=f"photo {i}"),
                mould_visible=True,
            )
            for i in (1, 2, 3)
        ],
        room_count_assessed=ef(value=1, source=Source.PHOTO, evidence="one room seen"),
        escalation_signals=[],
        urgency=ef(value=Urgency.ASAP, source=Source.EMAIL_BODY, evidence="urgent"),
        model_confidence_single_room=0.95,
    )


class TestPageCapForcesReview:
    """A PDF truncated at pdf.max_pages has unexamined pages that were never
    shown to the model. The cap must force REVIEW regardless of C1-C8 and the
    reason must never be silently dropped on AUTO_PUSH (SPEC §6.2, §4.2/§4.3;
    reviewer finding 1)."""

    def test_cap_forces_review_with_passing_extraction(self, tmp_path):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        cfg.pdf = PdfSettings(render_dpi=72, max_pages=2, min_embedded_px=64)

        raw = build_eml(
            subject="Mould quote",
            from_addr="jane@x.com.au",
            body_text="I'm the owner. Mould in the bathroom, just the one room. "
                      "Photos in the attached PDF. 0412 345 678, jane@x.com.au. ASAP.",
            attachments=[("report.pdf", "application/pdf", multi_page_pdf(4))],
        )
        eml = tmp_path / "capped.eml"
        eml.write_bytes(raw)
        email_id = hashlib.sha256(raw).hexdigest()[:16]

        fake = FakeExtractor({email_id: _passing_quote_request(email_id)})
        rec = process_email(eml, tmp_path / "out", cfg, fake)

        # The extraction passes C1-C8 on its own, but the cap must override.
        assert rec.route == Route.REVIEW, (
            f"page-cap must force REVIEW, got {rec.route}")
        assert "pdf_page_cap_exceeded" in rec.review_reasons
        # the reason is recorded in decision.json too, not just the log line
        decision = json.loads((Path(rec.output_dir) / "decision.json").read_text())
        assert "pdf_page_cap_exceeded" in decision["review_reasons"]

    def test_cap_reason_always_present_even_if_router_says_auto(self, tmp_path):
        """The old code dropped cap_reasons when route==AUTO_PUSH; verify it now
        flips the route and keeps the reason."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        cfg.pdf = PdfSettings(render_dpi=72, max_pages=1, min_embedded_px=64)

        raw = build_eml(
            subject="Mould quote",
            from_addr="jane@x.com.au",
            body_text="Owner, one bathroom, photo in PDF, 0412 345 678, jane@x.com.au, ASAP.",
            attachments=[("report.pdf", "application/pdf", multi_page_pdf(3))],
        )
        eml = tmp_path / "capped2.eml"
        eml.write_bytes(raw)
        email_id = hashlib.sha256(raw).hexdigest()[:16]

        fake = FakeExtractor({email_id: _passing_quote_request(email_id)})
        rec = process_email(eml, tmp_path / "out", cfg, fake)
        assert rec.route == Route.REVIEW
        assert "pdf_page_cap_exceeded" in rec.review_reasons


# --- delete-before-write for output folders (reviewer finding 4) ----------


def _tenant_review_quote_request(email_id: str) -> QuoteRequest:
    """An extraction that routes REVIEW via C6 (tenant requester)."""
    ef = ExtractedField
    return QuoteRequest(
        email_id=email_id,
        requester_type=ef(value=RequesterType.TENANT, source=Source.EMAIL_BODY,
                          evidence="I rent"),
        requester=Contact(
            name=ef(value="Tom Tenant", source=Source.EMAIL_BODY, evidence="Tom Tenant"),
            phone=ef(value="0412 345 678", source=Source.EMAIL_BODY,
                     evidence="0412 345 678"),
            email=ef(value="tom@x.com.au", source=Source.EMAIL_BODY,
                     evidence="tom@x.com.au"),
        ),
        property_address=Address(
            street=ef(value="12 Main St", source=Source.EMAIL_BODY, evidence="12 Main St"),
            suburb=ef(value="Toowong", source=Source.EMAIL_BODY, evidence="Toowong"),
            state=ef(value="QLD", source=Source.EMAIL_BODY, evidence="QLD"),
            postcode=ef(value="4066", source=Source.EMAIL_BODY, evidence="4066"),
        ),
        service_zone=ServiceZone.SEQ,
        rooms_claimed=[ef(value=RoomType.BATHROOM, source=Source.EMAIL_BODY,
                          evidence="bathroom")],
        room_count_stated=ef(value=1, source=Source.EMAIL_BODY, evidence="one bathroom"),
        room_count_assessed=ef(value=1, source=Source.PHOTO, evidence="one room seen"),
        escalation_signals=[],
        urgency=ef(value=Urgency.ASAP, source=Source.EMAIL_BODY, evidence="urgent"),
        model_confidence_single_room=0.95,
    )


class TestOutputFolderDeleteBeforeWrite:
    """Reprocessing must delete the email's prior output folder under both
    routes (SPEC §6.3, SC-7; reviewer finding 4)."""

    def test_stale_extraction_removed_on_failing_rerun(self, tmp_path):
        """Run successfully (writes extraction.json), then re-run with a raising
        extractor -> REVIEW with no extraction.json. The stale extraction.json
        from the first run must not linger next to the new decision."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        out = tmp_path / "out"

        # first run: success -> extraction.json present
        fake_extractor = FakeExtractor.combined(GOLDEN, ADV)
        rec1 = process_email(g01, out, cfg, fake_extractor)
        d1 = Path(rec1.output_dir)
        assert (d1 / "extraction.json").exists()

        # second run: extractor raises -> REVIEW, raw email preserved, no extraction
        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("model exploded")

        rec2 = process_email(g01, out, cfg, BoomExtractor())
        d2 = Path(rec2.output_dir)
        assert rec2.route == Route.REVIEW
        assert "pipeline_error:extract" in rec2.review_reasons
        # the stale extraction.json from run 1 must be gone
        assert not (d2 / "extraction.json").exists(), (
            "stale extraction.json from a prior run survived the re-run")
        # the raw email is preserved in the review folder
        assert (d2 / "g01_clean_bathroom_owner.eml").exists()

    def test_orphaned_folder_removed_on_route_flip(self, tmp_path):
        """With shadow_mode off, an email whose route flips between runs must
        not leave its prior output folder behind under the other route."""
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        cfg.routing.shadow_mode = False  # placement follows the actual route

        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        raw = g01.read_bytes()
        email_id = hashlib.sha256(raw).hexdigest()[:16]
        out = tmp_path / "out"

        # run 1: AUTO_PUSH -> outputs under AUTO_PUSH/<email_id>/
        fake_auto = FakeExtractor({email_id: _passing_quote_request(email_id)})
        rec1 = process_email(g01, out, cfg, fake_auto)
        assert rec1.route == Route.AUTO_PUSH
        auto_dir = out / "AUTO_PUSH" / email_id
        assert auto_dir.exists()
        assert (auto_dir / "extraction.json").exists()

        # run 2: REVIEW (tenant) -> outputs under REVIEW/<email_id>/
        fake_review = FakeExtractor({email_id: _tenant_review_quote_request(email_id)})
        rec2 = process_email(g01, out, cfg, fake_review)
        assert rec2.route == Route.REVIEW
        review_dir = out / "REVIEW" / email_id
        assert review_dir.exists()
        # the prior AUTO_PUSH folder must be gone (no orphan on route flip)
        assert not auto_dir.exists(), (
            "prior AUTO_PUSH folder orphaned after route flipped to REVIEW")
        # and the email does not exist under both routes simultaneously
        routes_with_email = [
            r for r in ("AUTO_PUSH", "REVIEW")
            if (out / r / email_id).exists()
        ]
        assert routes_with_email == ["REVIEW"]


# --- R1: page-cap reason preserved when extraction also fails ---------------


class TestR1PageCapReasonWithExtractFailure:
    """Carried-over round-3 finding R1: ``pdf_page_cap_exceeded`` was dropped
    when extraction subsequently failed. The cap is a hard gate failure (the
    PDF was truncated; unexamined pages could contain a second room) and must
    always appear in the reasons, even when the extractor then raises."""

    def test_cap_reason_present_alongside_extract_failure(self, tmp_path):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        cfg.pdf = PdfSettings(render_dpi=72, max_pages=2, min_embedded_px=64)

        raw = build_eml(
            subject="Mould quote",
            from_addr="jane@x.com.au",
            body_text="Owner, one bathroom, photos in PDF, 0412 345 678, "
                      "jane@x.com.au, ASAP.",
            attachments=[("report.pdf", "application/pdf", multi_page_pdf(4))],
        )
        eml = tmp_path / "capped3.eml"
        eml.write_bytes(raw)
        email_id = hashlib.sha256(raw).hexdigest()[:16]

        class BoomExtractor:
            def extract(self, body_text, images, sender=None):
                raise RuntimeError("extract exploded")

        rec = process_email(eml, tmp_path / "out", cfg, BoomExtractor())
        assert rec.route == Route.REVIEW
        assert "pipeline_error:extract" in rec.review_reasons
        # R1: the cap reason must NOT be dropped just because extraction failed
        assert "pdf_page_cap_exceeded" in rec.review_reasons, (
            "pdf_page_cap_exceeded was dropped when extraction also failed (R1)")
        # both reasons appear in decision.json too
        decision = json.loads((Path(rec.output_dir) / "decision.json").read_text())
        assert "pdf_page_cap_exceeded" in decision["review_reasons"]
        assert "pipeline_error:extract" in decision["review_reasons"]


# --- R2: templater partial write orphaning AUTO_PUSH folder (shadow off) ----


class TestR2TemplaterOrphan:
    """Carried-over round-3 finding R2: with shadow_mode OFF, the templater
    writes into AUTO_PUSH/<email_id>/ before raising, leaving a partial folder
    orphaned there when the route downgrades to REVIEW. The downgrade must
    remove the partial AUTO_PUSH folder."""

    def test_partial_autopush_folder_removed_on_template_failure(self, tmp_path,
                                                                  monkeypatch):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        cfg.routing.shadow_mode = False  # placement follows the actual route

        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        raw = g01.read_bytes()
        email_id = hashlib.sha256(raw).hexdigest()[:16]
        out = tmp_path / "out"

        # force a passing extraction -> AUTO_PUSH placement
        fake_auto = FakeExtractor({email_id: _passing_quote_request(email_id)})

        # make the templater raise AFTER it has written simpro_stub.json but
        # before quote.docx, so a partial AUTO_PUSH/<email_id>/ folder exists.
        import quote_intake.templater as templater_mod

        real_generate = templater_mod.generate_quote
        calls = {"n": 0}

        def boom_generate(qr, out_dir, settings):
            calls["n"] += 1
            # write the stub (the first thing generate_quote does)...
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "simpro_stub.json").write_text("{}")
            # ...then raise before quote.docx
            raise RuntimeError("docx blew up")

        monkeypatch.setattr(templater_mod, "generate_quote", boom_generate)

        rec = process_email(g01, out, cfg, fake_auto)
        # templater failure on AUTO_PUSH downgrades to REVIEW
        assert rec.route == Route.REVIEW
        assert "pipeline_error:template" in rec.review_reasons
        # R2: the partial AUTO_PUSH/<email_id>/ folder must be gone
        orphaned = out / "AUTO_PUSH" / email_id
        assert not orphaned.exists(), (
            "partial AUTO_PUSH folder orphaned after templater failure (R2)")
        # outputs land under REVIEW instead
        assert (out / "REVIEW" / email_id).exists()
        # the email does not exist under both routes simultaneously
        routes_with_email = [
            r for r in ("AUTO_PUSH", "REVIEW")
            if (out / r / email_id).exists()
        ]
        assert routes_with_email == ["REVIEW"]


# --- R4: two unreadable .eml files collide on REVIEW/unknown/ ---------------


class TestR4UnreadableCollision:
    """Carried-over round-3 finding R4: two unreadable .eml files in one run
    both became email_id "unknown" and collided on REVIEW/unknown/, the second
    overwriting the first's preserved raw email. Each must get its own folder."""

    def test_two_unreadable_emails_get_distinct_folders(self, tmp_path, cfg):
        out = tmp_path / "out"
        # two distinct unreadable files
        p1 = tmp_path / "bad1.eml"
        p2 = tmp_path / "bad2.eml"
        p1.write_bytes(b"garbage one \x00\x01")
        p2.write_bytes(b"garbage two \x02\x03 different bytes")

        rec1 = process_email(p1, out, cfg, FakeExtractor({}))
        rec2 = process_email(p2, out, cfg, FakeExtractor({}))

        assert rec1.route == Route.REVIEW
        assert rec2.route == Route.REVIEW
        assert "pipeline_error:parse" in rec1.review_reasons
        assert "pipeline_error:parse" in rec2.review_reasons
        # R4: distinct output dirs, not both REVIEW/unknown/
        assert Path(rec1.output_dir) != Path(rec2.output_dir), (
            "two unreadable emails collided on the same REVIEW folder (R4)")
        # each preserves its own raw email, neither overwrote the other
        assert (Path(rec1.output_dir) / "bad1.eml").exists()
        assert (Path(rec2.output_dir) / "bad2.eml").exists()
        # neither id is the bare "unknown"
        assert rec1.email_id != "unknown"
        assert rec2.email_id != "unknown"

    def test_unreadable_rerun_is_idempotent(self, tmp_path, cfg):
        """The disambiguated id is stable for the same file (path + bytes),
        so reprocessing clears and rewrites the same folder, no orphans."""
        out = tmp_path / "out"
        p = tmp_path / "bad.eml"
        p.write_bytes(b"garbage \x00\x01 payload")
        rec1 = process_email(p, out, cfg, FakeExtractor({}))
        rec2 = process_email(p, out, cfg, FakeExtractor({}))
        assert Path(rec1.output_dir) == Path(rec2.output_dir)
        # only one folder for this email (no orphan from the rerun)
        review_root = out / "REVIEW"
        matches = [d for d in review_root.iterdir() if d.is_dir()
                   and (d / "bad.eml").exists()]
        assert len(matches) == 1
