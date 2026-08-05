"""Tests for the CLI and eval harness (offline, fake extractor)."""

import json
from pathlib import Path

import pytest

from quote_intake.cli import main as cli_main
from quote_intake.config import ExtractorSettings, load_settings
from quote_intake.eval_harness import run_eval

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests" / "fixtures" / "golden"
ADV = ROOT / "tests" / "fixtures" / "adversarial"


# --- CLI run ---------------------------------------------------------------


class TestCliRun:
    def test_run_fake_over_golden(self, tmp_path, capsys):
        rc = cli_main(["run", str(GOLDEN), str(tmp_path / "out"), "--extractor", "fake"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "processed" in out
        # decision log written
        log = (tmp_path / "out" / "decisions.jsonl").read_text().strip().splitlines()
        assert len(log) == 12

    def test_run_missing_input_dir(self, tmp_path, capsys):
        rc = cli_main(["run", str(tmp_path / "nope"), str(tmp_path / "out"),
                       "--extractor", "fake"])
        assert rc == 1
        assert "not found" in capsys.readouterr().err

    def test_run_exit_zero_on_per_email_errors(self, tmp_path, capsys):
        # a directory with a corrupt eml still exits 0 (errors contained)
        in_dir = tmp_path / "in"
        in_dir.mkdir()
        (in_dir / "bad.eml").write_bytes(b"garbage\x00")
        rc = cli_main(["run", str(in_dir), str(tmp_path / "out"), "--extractor", "fake"])
        assert rc == 0
        assert "processed 1" in capsys.readouterr().out


# --- CLI eval --------------------------------------------------------------


class TestCliEval:
    def test_eval_all_fake(self, tmp_path, capsys):
        rc = cli_main(["eval", "all", "--output-dir", str(tmp_path)])
        assert rc == 0
        # report files written
        assert (tmp_path / "eval_report.md").exists()
        assert (tmp_path / "eval_report.json").exists()
        md = (tmp_path / "eval_report.md").read_text()
        assert "Eval Report" in md
        assert "SC-6" in md

    def test_eval_report_has_per_fixture_and_matrix(self, tmp_path):
        cli_main(["eval", "all", "--output-dir", str(tmp_path)])
        md = (tmp_path / "eval_report.md").read_text()
        assert "Per-fixture results" in md
        assert "confusion matrix" in md.lower()
        assert "Field accuracy" in md

    def test_eval_report_json_shape(self, tmp_path):
        cli_main(["eval", "all", "--output-dir", str(tmp_path)])
        j = json.loads((tmp_path / "eval_report.json").read_text())
        # SPEC §11 sets minimum 12 golden + 8 adversarial = 20; the review
        # protocol (§14 #7) adds adversarial fixtures, so the total is >= 20.
        assert j["total"] >= 20
        assert "sc6_pass" in j
        assert "confusion_matrix_room_count" in j


# --- eval harness direct ---------------------------------------------------


class TestEvalHarness:
    def test_sc6_passes_with_fake(self, tmp_path):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        md = run_eval([GOLDEN, ADV], cfg, live=False, out_dir=tmp_path)
        j = json.loads((tmp_path / "eval_report.json").read_text())
        # SC-6: zero AUTO_PUSH on adversarial + multi-room golden (fake extractor)
        assert j["sc6_pass"] is True
        assert j["sc6_violations"] == []

    def test_route_matches_all_fake(self, tmp_path):
        # SPEC §11 minimum is 12 golden + 8 adversarial = 20; the review
        # protocol (§14 #7) adds adversarial fixtures. With the fake extractor
        # feeding expected extractions, every fixture's route must match its
        # expected route (SC-4) — so route_matches == total, whatever total is.
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        run_eval([GOLDEN, ADV], cfg, live=False, out_dir=tmp_path)
        j = json.loads((tmp_path / "eval_report.json").read_text())
        assert j["total"] >= 20
        assert j["route_matches"] == j["total"]

    def test_adversarial_zero_auto_push(self, tmp_path):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        run_eval([ADV], cfg, live=False, out_dir=tmp_path)
        j = json.loads((tmp_path / "eval_report.json").read_text())
        for r in j["rows"]:
            assert r["actual_route"] != "AUTO_PUSH"

    def test_evidence_grounding_check_present(self, tmp_path):
        cfg = load_settings()
        cfg.extractor = ExtractorSettings(provider="fake")
        run_eval([GOLDEN, ADV], cfg, live=False, out_dir=tmp_path)
        md = (tmp_path / "eval_report.md").read_text()
        assert "Evidence grounding" in md
