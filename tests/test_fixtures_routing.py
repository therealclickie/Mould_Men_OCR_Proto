"""Validate fixtures: router.route on each expected quote_request reproduces
expected route + review_reasons (SC-4 isolation, offline)."""

import json
from pathlib import Path

import pytest

from quote_intake.config import load_settings
from quote_intake.models import ImageAsset, ImageRole, QuoteRequest, Route
from quote_intake.router import route

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "golden"
ADV = Path(__file__).resolve().parent / "fixtures" / "adversarial"


def _load_expected(directory: Path):
    out = []
    exp_dir = directory / "expected"
    if not exp_dir.exists():
        return out
    for jf in sorted(exp_dir.glob("*.json")):
        data = json.loads(jf.read_text(encoding="utf-8"))
        out.append((jf.stem, data))
    return out


golden_expected = _load_expected(GOLDEN)
adv_expected = _load_expected(ADV)


def _synthetic_images(data) -> list[ImageAsset]:
    """Reconstruct the stored ImageAsset set for a fixture faithfully from its
    committed .eml, so C3 sees what the pipeline would store (reviewer
    findings 2 + 3; round-6 Finding 5 harness note).

    Roles and ordering mirror ``pipeline._process_attachments`` (per PDF:
    rendered pages then embedded images; image attachments in order), and
    assessment hashes are assigned positionally exactly as ``FakeExtractor``
    grounds them (assessment i -> stored image i). Stored images beyond the
    assessed count keep a synthetic hash and stay *unassessed*, so C3's
    coverage check is exercised (a15: two photos stored, one assessed).
    A fixture whose email yields no stored images (e.g. a09's hallucinated
    photos, g12's no-photos email) gets an empty list and C3 must fail via
    the no-images path.
    """
    name = data.get("name", "")
    eml = next((d / f"{name}.eml" for d in (GOLDEN, ADV)
                if (d / f"{name}.eml").exists()), None)
    if eml is None:
        return []
    from quote_intake.config import load_settings
    from quote_intake.email_parser import parse_eml
    from quote_intake.pdf_processor import process_pdf

    parsed = parse_eml(eml)
    settings = load_settings()
    entries: list[tuple[ImageRole, int | None]] = []  # (role, page_text_chars)
    for att in parsed.attachments:
        mime = att.mime.lower()
        if mime == "application/pdf" or att.filename.lower().endswith(".pdf"):
            try:
                result = process_pdf(att.content, att.filename, settings.pdf)
            except Exception:
                continue  # corrupt PDF stores nothing (a08)
            for rp in result.rendered_pages:
                text = (result.pages_text[rp.page - 1]
                        if rp.page - 1 < len(result.pages_text) else "")
                entries.append((ImageRole.RENDERED_PAGE,
                                len("".join(text.split()))))
            entries.extend((ImageRole.PDF_EMBEDDED, None)
                           for _ in result.embedded_images)
        else:
            entries.append((ImageRole.ATTACHMENT, None))
    hashes = [p.get("image_hash", "") for p in
              data["quote_request"].get("photo_assessment", [])]
    images: list[ImageAsset] = []
    for i, (role, chars) in enumerate(entries):
        h = hashes[i] if i < len(hashes) and hashes[i] else f"unassessed{i}"
        images.append(ImageAsset(hash=h, role=role,
                                 stored_path=f"images/x/{h}.png",
                                 page_text_chars=chars))
    return images


def _assert_routing(data, set_label):
    # pipeline_error fixtures (a08 corrupt PDF, a18 unreadable image) expect a
    # route the *pipeline* forces — the bare router never sees the error, so
    # both the reason and the route assertion defer to the pipeline-level
    # tests (test_pipeline_golden.test_adversarial_all_review and the unit
    # pipeline tests). Round-6 review, Finding 5 test-harness note.
    if any(r.startswith("pipeline_error")
           for r in data["expected_review_reasons"]):
        return
    qr = QuoteRequest.model_validate(data["quote_request"])
    cfg = load_settings()
    # service_zone may need recomputation if the expected JSON's postcode-based
    # zone drifted; recompute from postcode to be safe.
    from quote_intake.config import lookup_service_zone
    pc = qr.property_address.postcode.value
    qr.service_zone = lookup_service_zone(pc, cfg) if pc else qr.service_zone
    images = _synthetic_images(data)
    decision = route(qr, images, cfg)
    expected_route = Route(data["expected_route"])
    assert decision.route == expected_route, (
        f"{set_label} {data.get('name')}: route {decision.route} != {expected_route}")
    expected_reasons = data["expected_review_reasons"]
    # Reasons are a set; the router emits in C1->C8 order but the expected
    # JSON lists them in logical order. Compare as sets.
    assert set(decision.review_reasons) == set(expected_reasons), (
        f"{set_label} {data.get('name')}: reasons {sorted(decision.review_reasons)} "
        f"!= {sorted(expected_reasons)}")


@pytest.mark.parametrize("stem,data", golden_expected)
def test_golden_fixture_routing(stem, data):
    _assert_routing(data, "golden")


@pytest.mark.parametrize("stem,data", adv_expected)
def test_adversarial_fixture_routing(stem, data):
    _assert_routing(data, "adversarial")


def test_golden_fixture_count():
    # SPEC §11 sets a minimum of 12 golden; the review protocol (§14 #7) may
    # add more. Assert >= so reviewer-added fixtures don't break the count.
    assert len(golden_expected) >= 12


def test_adversarial_fixture_count():
    # SPEC §11 sets a minimum of 8 adversarial; the reviewer must add at least
    # two more (§14 #7). Assert >= so those additions don't break the count.
    assert len(adv_expected) >= 8


def test_golden_expected_mix_5_auto_7_review():
    auto = sum(1 for _, d in golden_expected if d["expected_route"] == "AUTO_PUSH")
    review = sum(1 for _, d in golden_expected if d["expected_route"] == "REVIEW")
    assert auto == 5, f"expected 5 AUTO_PUSH golden, got {auto}"
    assert review == 7, f"expected 7 REVIEW golden, got {review}"


def test_adversarial_all_review():
    for _, d in adv_expected:
        assert d["expected_route"] == "REVIEW", d.get("name")
