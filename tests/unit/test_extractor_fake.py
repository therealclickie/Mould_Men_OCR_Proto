"""Unit tests for quote_intake.extractor (FakeExtractor + protocol)."""

from quote_intake.extractor import FakeExtractor, VisionExtractor, make_extractor
from quote_intake.config import Settings, ExtractorSettings
from quote_intake.models import QuoteRequest
import json
from pathlib import Path

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "golden"
ADV = Path(__file__).resolve().parents[1] / "fixtures" / "adversarial"


def test_fake_extractor_is_vision_extractor():
    fx = FakeExtractor({})
    assert isinstance(fx, VisionExtractor)


def test_fake_extractor_returns_fixture_for_known_email():
    fx = FakeExtractor.combined(GOLDEN, ADV)
    # load one expected file
    exps = list((GOLDEN / "expected").glob("*.json"))
    assert len(exps) >= 12
    data = json.loads(exps[0].read_text(encoding="utf-8"))
    email_id = data["email_id"]
    # build a minimal images list carrying the email_id in stored_path
    from quote_intake.models import ImageAsset, ImageRole
    imgs = [ImageAsset(hash="h", role=ImageRole.ATTACHMENT,
                       stored_path=f"images/{email_id}/h.png")]
    qr = fx.extract("body", imgs)
    assert qr.email_id == email_id


def test_fake_extractor_unknown_email_returns_empty():
    fx = FakeExtractor({})
    from quote_intake.models import ImageAsset, ImageRole
    imgs = [ImageAsset(hash="h", role=ImageRole.ATTACHMENT,
                       stored_path="images/unknownid/h.png")]
    qr = fx.extract("body", imgs)
    assert isinstance(qr, QuoteRequest)
    assert qr.email_id == "unknownid"


def test_make_extractor_fake_no_fixtures():
    s = Settings(extractor=ExtractorSettings(provider="fake"))
    ex = make_extractor(s)
    assert isinstance(ex, FakeExtractor)


def test_make_extractor_unknown_provider_defaults_fake():
    s = Settings(extractor=ExtractorSettings(provider="weird"))
    ex = make_extractor(s)
    assert isinstance(ex, FakeExtractor)


def test_make_extractor_unknown_provider_with_fixtures_is_usable():
    """reviewer finding 9: with fixtures_dirs provided, the unknown-provider
    branch previously passed a FakeExtractor *instance* as the fixtures_map, so
    the first lookup raised TypeError. It must build a combined map instead."""
    s = Settings(extractor=ExtractorSettings(provider="weird"))
    ex = make_extractor(s, fixtures_dirs=[GOLDEN, ADV])
    assert isinstance(ex, FakeExtractor)
    # it must actually be usable, not a TypeError bomb
    exps = list((GOLDEN / "expected").glob("*.json"))
    data = json.loads(exps[0].read_text(encoding="utf-8"))
    email_id = data["email_id"]
    from quote_intake.models import ImageAsset, ImageRole
    imgs = [ImageAsset(hash="h", role=ImageRole.ATTACHMENT,
                       stored_path=f"images/{email_id}/h.png")]
    qr = ex.extract("body", imgs)
    assert qr.email_id == email_id
