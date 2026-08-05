"""Golden pipeline tests (SPEC §13.2) + idempotency (SC-7) + shadow mode (SC-9)."""

import json
from pathlib import Path

import pytest

from quote_intake.config import ExtractorSettings, Settings, load_settings
from quote_intake.extractor import FakeExtractor
from quote_intake.models import Route
from quote_intake.pipeline import process_email

ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT / "fixtures" / "golden"
ADV = ROOT / "fixtures" / "adversarial"


@pytest.fixture
def cfg() -> Settings:
    s = load_settings()
    s.extractor = ExtractorSettings(provider="fake")
    return s


@pytest.fixture
def fake_extractor() -> FakeExtractor:
    return FakeExtractor.combined(GOLDEN, ADV)


def _expected_for(eml_path: Path, directory: Path) -> dict | None:
    import hashlib
    raw = eml_path.read_bytes()
    email_id = hashlib.sha256(raw).hexdigest()[:16]
    exp = directory / "expected" / f"{email_id}.json"
    if exp.exists():
        return json.loads(exp.read_text(encoding="utf-8"))
    return None


# --- SC-1: end-to-end over golden, zero unhandled exceptions ---------------


@pytest.mark.parametrize("eml", sorted(GOLDEN.glob("*.eml")))
def test_golden_pipeline_end_to_end(eml, tmp_path, cfg, fake_extractor):
    rec = process_email(eml, tmp_path / "out", cfg, fake_extractor)
    # every email yields a decision-log line + output folder
    assert Path(rec.output_dir).exists()
    exp = _expected_for(eml, GOLDEN)
    assert exp is not None
    assert rec.route == Route(exp["expected_route"])
    if not any(r.startswith("pipeline_error") for r in exp["expected_review_reasons"]):
        assert set(rec.review_reasons) == set(exp["expected_review_reasons"])


# --- SC-9: shadow mode places all outputs in REVIEW while logging would-be route


@pytest.mark.parametrize("eml", sorted(GOLDEN.glob("*.eml")))
def test_shadow_mode_all_in_review_folder(eml, tmp_path, cfg, fake_extractor):
    assert cfg.routing.shadow_mode is True
    rec = process_email(eml, tmp_path / "out", cfg, fake_extractor)
    # outputs always land under REVIEW/ when shadow_mode is true
    assert "REVIEW" in Path(rec.output_dir).parts, rec.output_dir
    # but the decision.json records the would-be route
    decision = json.loads((Path(rec.output_dir) / "decision.json").read_text())
    exp = _expected_for(eml, GOLDEN)
    assert decision["route"] == exp["expected_route"]


# --- SC-2: image extraction counts -----------------------------------------


@pytest.mark.parametrize("eml", sorted(GOLDEN.glob("*.eml")))
def test_image_counts(eml, tmp_path, cfg, fake_extractor):
    rec = process_email(eml, tmp_path / "out", cfg, fake_extractor)
    exp = _expected_for(eml, GOLDEN)
    email_id = rec.email_id
    manifest = json.loads(
        (tmp_path / "out" / "images" / email_id / "manifest.json").read_text())
    assert len(manifest["images"]) == exp["expected_image_count"], (
        f"{eml.name}: {len(manifest['images'])} != {exp['expected_image_count']}")


# --- SC-7: idempotency -----------------------------------------------------


def test_idempotency_byte_identical(tmp_path, cfg, fake_extractor):
    eml = next(GOLDEN.glob("g01_*.eml"))
    out = tmp_path / "out"
    rec1 = process_email(eml, out, cfg, fake_extractor)
    # snapshot manifests + extraction
    m1 = (out / "images" / rec1.email_id / "manifest.json").read_bytes()
    e1 = (Path(rec1.output_dir) / "extraction.json").read_bytes()
    img_files_1 = sorted(
        p.name for p in (out / "images" / rec1.email_id).iterdir() if p.suffix in (".png", ".jpg"))
    # second run
    rec2 = process_email(eml, out, cfg, fake_extractor, timestamp=rec1.ts)
    m2 = (out / "images" / rec2.email_id / "manifest.json").read_bytes()
    e2 = (Path(rec2.output_dir) / "extraction.json").read_bytes()
    img_files_2 = sorted(
        p.name for p in (out / "images" / rec2.email_id).iterdir() if p.suffix in (".png", ".jpg"))
    assert m1 == m2  # byte-identical manifest
    assert e1 == e2  # byte-identical extraction.json
    assert img_files_1 == img_files_2  # no orphaned / missing image files


def test_idempotency_no_orphans_after_reprocess(tmp_path, cfg, fake_extractor):
    eml = next(GOLDEN.glob("g01_*.eml"))
    out = tmp_path / "out"
    process_email(eml, out, cfg, fake_extractor)
    # corrupt the image dir with an orphan file
    email_id = hashlib_sha256(eml.read_bytes())[:16]
    (out / "images" / email_id / "orphan.png").write_bytes(b"fake")
    # reprocess -> orphan must be gone (delete-before-write)
    process_email(eml, out, cfg, fake_extractor)
    assert not (out / "images" / email_id / "orphan.png").exists()


def hashlib_sha256(b: bytes):
    import hashlib
    return hashlib.sha256(b).hexdigest()


# --- decision log integrity ------------------------------------------------


def test_decision_log_one_line_per_email(tmp_path, cfg, fake_extractor):
    emls = sorted(GOLDEN.glob("*.eml"))
    out = tmp_path / "out"
    for eml in emls:
        process_email(eml, out, cfg, fake_extractor)
    log_lines = (out / "decisions.jsonl").read_text().strip().splitlines()
    assert len(log_lines) == len(emls)
    for line in log_lines:
        d = json.loads(line)
        assert "ts" in d and "email_id" in d and "route" in d
        assert d["shadow_mode"] is True


# --- adversarial: all REVIEW, zero AUTO_PUSH -------------------------------


@pytest.mark.parametrize("eml", sorted(ADV.glob("*.eml")))
def test_adversarial_all_review(eml, tmp_path, cfg, fake_extractor):
    rec = process_email(eml, tmp_path / "out", cfg, fake_extractor)
    assert rec.route == Route.REVIEW, f"{eml.name} routed {rec.route} (must be REVIEW)"
