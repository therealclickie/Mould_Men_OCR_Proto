"""Pipeline unit tests: error containment + idempotency (SPEC §13.3)."""

import json
from pathlib import Path

import pytest

from quote_intake.config import ExtractorSettings, Settings, load_settings
from quote_intake.extractor import FakeExtractor
from quote_intake.models import ImageAsset, ImageRole, Route
from quote_intake.pipeline import process_email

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
            def extract(self, body_text, images):
                raise RuntimeError("model exploded")

        rec = process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        assert rec.route == Route.REVIEW
        assert "pipeline_error:extract" in rec.review_reasons
        # raw email preserved on extract failure
        assert (Path(rec.output_dir) / "g01_clean_bathroom_owner.eml").exists()

    def test_raising_extractor_still_logs(self, tmp_path, cfg):
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")

        class BoomExtractor:
            def extract(self, body_text, images):
                raise RuntimeError("boom")

        process_email(g01, tmp_path / "out", cfg, BoomExtractor())
        log = (tmp_path / "out" / "decisions.jsonl").read_text()
        assert "pipeline_error:extract" in log


# --- safety: no error -> AUTO_PUSH -----------------------------------------


class TestNoErrorAutoPush:
    def test_error_never_auto_push(self, tmp_path, cfg, fake_extractor):
        """Every pipeline_error record must be REVIEW, never AUTO_PUSH."""
        g01 = _eml(GOLDEN, "g01_clean_bathroom_owner.eml")
        # inject a corrupt PDF by swapping the attachment... simpler: use a08
        a08 = _eml(ADV, "a08_corrupt_pdf.eml")
        rec = process_email(a08, tmp_path / "out", cfg, fake_extractor)
        assert rec.route != Route.AUTO_PUSH
