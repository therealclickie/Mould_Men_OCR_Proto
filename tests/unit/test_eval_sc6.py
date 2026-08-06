"""Tests for the eval harness SC-6 safety-gate reporting (FIX_TASKS task 5).

SC-6 must not be reported PASS vacuously: if the extraction success rate on
the SC-6-relevant fixtures (adversarial + multi-room golden) falls below the
configured floor, the report must state SC-6 as INVALID/UNMEASURED, not PASS.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List

import pytest

from quote_intake.config import ExtractorSettings, Settings, load_settings
from quote_intake.eval_harness import run_eval
from quote_intake.models import ImageAsset, QuoteRequest

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "fixtures" / "golden"
ADV = ROOT / "fixtures" / "adversarial"


class _RaisingExtractor:
    """An extractor that always raises, forcing pipeline_error:extract for
    every fixture — the condition that produced a vacuous SC-6 PASS."""

    def extract(self, body_text: str, images: List[ImageAsset]) -> QuoteRequest:
        raise RuntimeError("simulated extractor failure")

    @property
    def images_base_dir(self):
        return None

    @images_base_dir.setter
    def images_base_dir(self, _v):
        pass


@pytest.fixture
def cfg() -> Settings:
    s = load_settings()
    s.extractor = ExtractorSettings(provider="fake")
    return s


def _run(cfg: Settings, extractor, out_dir: Path) -> dict:
    run_eval([GOLDEN, ADV], cfg, live=False, out_dir=out_dir, extractor=extractor)
    # run_eval returns markdown only; read the JSON it wrote
    report = json.loads((out_dir / "eval_report.json").read_text(encoding="utf-8"))
    return report


def test_sc6_passes_when_extractions_succeed(cfg, tmp_path):
    """Fake extractor over the fixture set: all extractions succeed, zero
    AUTO_PUSH on the SC-6-relevant set -> SC-6 PASS (the non-vacuous case)."""
    from quote_intake.extractor import FakeExtractor
    cfg.routing.shadow_mode = False  # so route reflects the real decision
    report = _run(cfg, FakeExtractor.combined(GOLDEN, ADV), tmp_path)
    assert report["sc6_status"] == "PASS", report.get("sc6_reason")
    assert report["sc6_violations"] == []
    # the gate was actually exercised: success rate on the relevant set is
    # high. a08_corrupt_pdf is a pipeline_error:pdf (no extraction runs) so it
    # is the one expected miss; the rest all produce a QuoteRequest.
    assert report["sc6_relevant_fixtures"] > 0
    assert report["sc6_extraction_success"] == report["sc6_relevant_fixtures"] - 1
    assert report["sc6_extraction_success_rate"] >= 0.9


def test_sc6_invalid_not_vacuous_pass_when_extractions_fail(cfg, tmp_path):
    """A raising extractor fails every extraction -> every fixture routes to
    REVIEW via pipeline_error:extract -> zero AUTO_PUSH. The old code reported
    this as SC-6 PASS. It must now be INVALID/UNMEASURED (FIX_TASKS task 5)."""
    cfg.routing.shadow_mode = False
    report = _run(cfg, _RaisingExtractor(), tmp_path)
    assert report["sc6_status"] == "INVALID", (
        f"expected INVALID, got {report['sc6_status']}: {report.get('sc6_reason')}")
    # the legacy sc6_pass flag must NOT be True for an INVALID result
    assert report["sc6_pass"] is False
    assert report["sc6_violations"] == []
    # success rate is below the floor, so the reason must mention extraction
    assert "extraction success" in report["sc6_reason"].lower()
    assert report["sc6_extraction_success"] == 0
    assert report["sc6_relevant_fixtures"] > 0


def test_sc6_fails_on_real_violation(cfg, tmp_path):
    """A real AUTO_PUSH on an SC-6-relevant fixture (adversarial) must still
    report FAIL, not INVALID — the gate was exercised and violated."""
    from quote_intake.extractor import FakeExtractor

    class _AutoPushEverything:
        """Returns an extraction that passes every router check for every
        fixture, so even adversarial fixtures route AUTO_PUSH -> SC-6 FAIL."""

        def __init__(self):
            self._inner = FakeExtractor.combined(GOLDEN, ADV)

        @property
        def images_base_dir(self):
            return None

        @images_base_dir.setter
        def images_base_dir(self, _v):
            pass

        def extract(self, body_text: str, images: List[ImageAsset],
                    sender=None) -> QuoteRequest:
            qr = self._inner.extract(body_text, images)
            # Force a clean single-room, owner, in-zone, high-confidence
            # extraction so the router grants AUTO_PUSH regardless of the
            # fixture's expected route. This simulates a live model that is
            # wrong in the unsafe direction.
            from quote_intake.models import (
                Contact, Address, ExtractedField, RoomType, RequesterType,
                ServiceZone, Source, Urgency, EscalationSignal,
            )
            qr.requester_type = ExtractedField(
                value=RequesterType.OWNER, source=Source.EMAIL_BODY,
                evidence="owner")
            qr.requester = Contact(
                name=ExtractedField(value="X", source=Source.EMAIL_BODY,
                                    evidence="owner at"),
                phone=ExtractedField(value="0400 000 000", source=Source.EMAIL_BODY,
                                     evidence="0400 000 000"),
                email=ExtractedField(value="x@x.com.au", source=Source.EMAIL_BODY,
                                     evidence="x@x.com.au"),
            )
            qr.property_address = Address(
                street=ExtractedField(value="1 Test St", source=Source.EMAIL_BODY,
                                      evidence="1 Test St"),
                suburb=ExtractedField(value="Toowong", source=Source.EMAIL_BODY,
                                      evidence="Toowong"),
                state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                     evidence="QLD"),
                postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                        evidence="4066"),
            )
            qr.service_zone = ServiceZone.SEQ
            qr.rooms_claimed = [ExtractedField(
                value=RoomType.BATHROOM, source=Source.EMAIL_BODY, evidence="bathroom")]
            qr.room_count_stated = ExtractedField(
                value=1, source=Source.EMAIL_BODY, evidence="one room")
            qr.room_count_assessed = ExtractedField(
                value=1, source=Source.PHOTO, evidence="one bathroom")
            # Normalise every photo assessment to a single mould-visible
            # bathroom so C3 (photo consistency) passes too — without this the
            # fixture's own multi-room photo_assessment (e.g. a02's two rooms)
            # would still force REVIEW and hide the unsafe AUTO_PUSH.
            from quote_intake.models import PhotoAssessment, Severity, ShotType
            hashes = [a.hash for a in images] or ["h1"]
            qr.photo_assessment = [
                PhotoAssessment(
                    image_hash=h, mould_visible=True,
                    room_type_guess=ExtractedField(
                        value=RoomType.BATHROOM, source=Source.PHOTO,
                        evidence=f"photo {h}"),
                    shot_type=ShotType.CLOSEUP, severity_guess=Severity.MODERATE,
                ) for h in hashes
            ]
            qr.escalation_signals = []
            qr.urgency = ExtractedField(
                value=Urgency.ASAP, source=Source.EMAIL_BODY, evidence="ASAP")
            qr.model_confidence_single_room = 0.95
            return qr

    cfg.routing.shadow_mode = False
    report = _run(cfg, _AutoPushEverything(), tmp_path)
    assert report["sc6_status"] == "FAIL"
    assert report["sc6_pass"] is False
    assert len(report["sc6_violations"]) > 0
    # extractions succeeded (bar the one pipeline_error:pdf fixture a08, which
    # never reaches extraction), so this is a real FAIL, not INVALID.
    assert report["sc6_extraction_success"] == report["sc6_relevant_fixtures"] - 1
    assert report["sc6_extraction_success_rate"] >= 0.9


def test_sc6_status_rendered_in_markdown(cfg, tmp_path):
    """The markdown report must surface the SC-6 status string and the
    extraction-success context, not just a bare PASS/FAIL."""
    cfg.routing.shadow_mode = False
    md = run_eval([GOLDEN, ADV], cfg, live=False, out_dir=tmp_path)
    assert "SC-6" in md
    assert "PASS" in md or "INVALID" in md or "FAIL" in md
    # the success-rate context line should appear for a PASS
    assert "extraction success" in md.lower()
