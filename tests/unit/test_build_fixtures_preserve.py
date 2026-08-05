"""Test that build_fixtures preserves reviewer-authored fixtures (R3).

Re-running the builder must NOT delete fixtures it did not generate — the
reviewer-authored adversarial fixtures a09-a12 (and any future hand-written
additions) must survive a rebuild. The builder only removes files whose name
is in its own known-generated set.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADV = ROOT / "tests" / "fixtures" / "adversarial"
GOLDEN = ROOT / "tests" / "fixtures" / "golden"

# Reviewer-authored fixtures (commit de6ceaa + 39849ef) that the builder must
# not touch. These are NOT in BUILDER_ADVERSARIAL_NAMES.
REVIEWER_ADVERSARIAL_NAMES = {
    "a09_hallucinated_photos", "a10_subfloor_single_room",
    "a11_confident_spreading", "a12_inferred_postcode",
}


def _expected_names(directory: Path) -> set[str]:
    names: set[str] = set()
    exp = directory / "expected"
    if exp.exists():
        for jf in exp.glob("*.json"):
            try:
                data = json.loads(jf.read_text(encoding="utf-8"))
                names.add(data.get("name"))
            except Exception:
                pass
    return names


def test_reviewer_adversarial_fixtures_present():
    """The reviewer-authored a09-a12 fixtures must be on disk and in expected/."""
    for name in REVIEWER_ADVERSARIAL_NAMES:
        assert (ADV / f"{name}.eml").exists(), f"{name}.eml missing"
    names = _expected_names(ADV)
    missing = REVIEWER_ADVERSARIAL_NAMES - names
    assert not missing, f"reviewer fixtures missing from expected/: {missing}"


def test_build_fixtures_preserves_reviewer_fixtures():
    """Running the builder must not delete a09-a12 (FIX_TASKS finding R3).

    Snapshots the reviewer fixtures, runs the builder, and asserts they are
    byte-identical afterwards. The builder may regenerate its own a01-a08 but
    must leave a09-a12 (which it did not author) untouched.
    """
    # snapshot reviewer fixtures before rebuild
    before: dict[str, bytes] = {}
    for name in REVIEWER_ADVERSARIAL_NAMES:
        eml = ADV / f"{name}.eml"
        assert eml.exists(), f"{name}.eml missing before rebuild"
        before[f"{name}.eml"] = eml.read_bytes()
    exp_before: dict[str, bytes] = {}
    for name in REVIEWER_ADVERSARIAL_NAMES:
        # find the expected JSON carrying this name
        for jf in (ADV / "expected").glob("*.json"):
            data = json.loads(jf.read_text(encoding="utf-8"))
            if data.get("name") == name:
                exp_before[f"{name}"] = jf.read_bytes()
                break

    # run the builder as a subprocess (matches `python -m tests.fixtures.build_fixtures`)
    result = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.build_fixtures"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, (
        f"build_fixtures failed: {result.stderr or result.stdout}")

    # reviewer fixtures must be byte-identical after rebuild
    for name in REVIEWER_ADVERSARIAL_NAMES:
        after = (ADV / f"{name}.eml").read_bytes()
        assert after == before[f"{name}.eml"], (
            f"{name}.eml was modified by the rebuild (R3: must be preserved)")
    for name, blob in exp_before.items():
        # re-locate the expected JSON for this name after rebuild
        for jf in (ADV / "expected").glob("*.json"):
            data = json.loads(jf.read_text(encoding="utf-8"))
            if data.get("name") == name:
                assert jf.read_bytes() == blob, (
                    f"expected/{name} JSON was modified by the rebuild "
                    f"(R3: must be preserved)")
                break
        else:
            raise AssertionError(
                f"expected/{name} JSON deleted by rebuild (R3: must be preserved)")


def test_build_fixtures_does_not_reduce_fixture_count():
    """Rebuilding must not reduce the total adversarial fixture count below
    the reviewer + builder set (12 = 8 builder + 4 reviewer)."""
    total = len(list(ADV.glob("*.eml")))
    assert total >= 12, f"expected >=12 adversarial .eml, got {total}"
    golden_total = len(list(GOLDEN.glob("*.eml")))
    assert golden_total >= 12, f"expected >=12 golden .eml, got {golden_total}"
