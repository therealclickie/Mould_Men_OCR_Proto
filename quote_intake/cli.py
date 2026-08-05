"""CLI for quote-intake (SPEC §10).

    quote-intake run  <input_dir> <output_dir> [--config config.yaml] [--extractor fake]
    quote-intake eval <fixture_set> [--live]     # golden | adversarial | all

``run`` processes every ``.eml`` in ``input_dir``, writes outputs per §6.7,
prints a one-line summary per email and a final tally. Exit code 0 unless the
harness itself crashes (per-email exceptions are contained to REVIEW by the
pipeline).

``eval`` runs the eval harness over a fixture set. ``--live`` is the only path
that touches the real API (SPEC §13.4); without it the fake extractor is used.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List

from quote_intake.config import ExtractorSettings, load_settings
from quote_intake.extractor import FakeExtractor, make_extractor
from quote_intake.models import Route
from quote_intake.pipeline import process_directory

# Fixture dirs resolved relative to the repo root.
_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIRS = {
    "golden": _ROOT / "tests" / "fixtures" / "golden",
    "adversarial": _ROOT / "tests" / "fixtures" / "adversarial",
}


def _resolve_extractor(args, settings, fixture_dirs):
    """Choose extractor from CLI flag + config. ``--extractor fake`` forces fake."""
    if getattr(args, "extractor", None) == "fake":
        return FakeExtractor.combined(*fixture_dirs) if fixture_dirs else FakeExtractor({})
    # else use config provider (anthropic or fake)
    return make_extractor(settings, fixture_dirs or None)


def cmd_run(args) -> int:
    settings = load_settings(args.config)
    if args.extractor:
        # override provider in settings so extractor label is correct
        settings.extractor = ExtractorSettings(
            provider=args.extractor,
            model=settings.extractor.model,
            max_retries=settings.extractor.max_retries,
        )
    fixture_dirs = [FIXTURE_DIRS["golden"], FIXTURE_DIRS["adversarial"]]
    extractor = _resolve_extractor(args, settings, fixture_dirs)
    in_dir = Path(args.input_dir)
    out_dir = Path(args.output_dir)
    if not in_dir.exists():
        print(f"input directory not found: {in_dir}", file=sys.stderr)
        return 1
    try:
        records = process_directory(in_dir, out_dir, settings, extractor)
    except Exception as exc:
        # The harness itself crashed (not a per-email error).
        print(f"harness error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_eval(args) -> int:
    from quote_intake.eval_harness import run_eval  # lazy; eval harness built next
    sets: List[str]
    if args.fixture_set == "all":
        sets = ["golden", "adversarial"]
    else:
        sets = [args.fixture_set]
    fixture_dirs = [FIXTURE_DIRS[s] for s in sets if FIXTURE_DIRS[s].exists()]
    settings = load_settings(args.config)
    live = bool(args.live)
    if live:
        settings.extractor = ExtractorSettings(
            provider="anthropic",
            model=settings.extractor.model,
            max_retries=settings.extractor.max_retries,
        )
    else:
        settings.extractor = ExtractorSettings(provider="fake")
    try:
        report = run_eval(fixture_dirs, settings, live=live,
                          out_dir=Path(args.output_dir) if args.output_dir else None)
    except Exception as exc:
        print(f"eval harness error: {exc}", file=sys.stderr)
        return 1
    print(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quote-intake",
                                description="Mouldmen quote intake prototype")
    sub = p.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="process .eml files in a directory")
    run_p.add_argument("input_dir")
    run_p.add_argument("output_dir")
    run_p.add_argument("--config", default=None)
    run_p.add_argument("--extractor", choices=["fake", "anthropic"], default=None)
    run_p.set_defaults(func=cmd_run)

    eval_p = sub.add_parser("eval", help="run the eval harness over fixtures")
    eval_p.add_argument("fixture_set", choices=["golden", "adversarial", "all"])
    eval_p.add_argument("--live", action="store_true",
                        help="use the real Anthropic extractor (costs API calls)")
    eval_p.add_argument("--config", default=None)
    eval_p.add_argument("--output-dir", default=None,
                        help="where to write eval_report.md/json (default: cwd)")
    eval_p.set_defaults(func=cmd_eval)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
