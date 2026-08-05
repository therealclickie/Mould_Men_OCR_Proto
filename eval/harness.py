"""Eval harness entry point (SPEC §5 layout).

The implementation lives in quote_intake.eval_harness so the CLI can import it;
this module re-exports it for the spec-mandated eval/ location.
"""

from quote_intake.eval_harness import run_eval  # noqa: F401

if __name__ == "__main__":
    import sys
    from pathlib import Path
    from quote_intake.config import load_settings
    sets = sys.argv[1:] or ["all"]
    fixture_root = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
    dirs = []
    if "all" in sets or "golden" in sets:
        dirs.append(fixture_root / "golden")
    if "all" in sets or "adversarial" in sets:
        dirs.append(fixture_root / "adversarial")
    settings = load_settings()
    print(run_eval(dirs, settings, live=False))
