"""Test that build_fixtures preserves reviewer-authored fixtures (R3), and that
running the offline suite does not rewrite committed fixtures (finding 4).

Re-running the builder must NOT delete fixtures it did not generate — the
reviewer-authored adversarial fixtures a09-a12 (and any future hand-written
additions) must survive a rebuild. The builder only removes files whose name
is in its own known-generated set.

Finding 4: the builder is deterministic (same inputs -> same bytes -> same
email_ids) and the preserve check runs against a *temporary copy* of the
fixture tree, so a normal ``pytest`` run must leave the committed fixtures
byte-identical and never orphan expected/ JSONs.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADV = ROOT / "tests" / "fixtures" / "adversarial"
GOLDEN = ROOT / "tests" / "fixtures" / "golden"

# Reviewer-authored fixtures (commit de6ceaa + 39849ef + round-3 a13/a14) that
# the builder must not touch. These are NOT in BUILDER_ADVERSARIAL_NAMES.
REVIEWER_ADVERSARIAL_NAMES = {
    "a09_hallucinated_photos", "a10_subfloor_single_room",
    "a11_confident_spreading", "a12_inferred_postcode",
    "a13_boundary_out_of_zone", "a14_unstated_room_count",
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
    """The reviewer-authored a09-a14 fixtures must be on disk and in expected/."""
    for name in REVIEWER_ADVERSARIAL_NAMES:
        assert (ADV / f"{name}.eml").exists(), f"{name}.eml missing"
    names = _expected_names(ADV)
    missing = REVIEWER_ADVERSARIAL_NAMES - names
    assert not missing, f"reviewer fixtures missing from expected/: {missing}"


def test_build_fixtures_preserves_reviewer_fixtures(tmp_path):
    """Running the builder must not delete a09-a14 (FIX_TASKS finding R3).

    Snapshots the reviewer fixtures, runs the builder against a *temporary
    copy* of the fixture tree (finding 4: never rewrite committed fixtures
    from a test), and asserts the reviewer fixtures are byte-identical
    afterwards. The builder may regenerate its own a01-a08 but must leave
    a09-a14 (which it did not author) untouched.
    """
    # Copy the whole fixtures tree into a temp dir and run the builder there,
    # pointing it at the copy via the FIXTURES_ROOT env var. This keeps the
    # committed tree pristine regardless of builder output (finding 4).
    tmp_fixtures = tmp_path / "fixtures"
    shutil.copytree(ROOT / "tests" / "fixtures", tmp_fixtures)
    tmp_adv = tmp_fixtures / "adversarial"
    tmp_golden = tmp_fixtures / "golden"

    # snapshot reviewer fixtures in the *committed* tree before rebuild
    before: dict[str, bytes] = {}
    for name in REVIEWER_ADVERSARIAL_NAMES:
        eml = ADV / f"{name}.eml"
        assert eml.exists(), f"{name}.eml missing before rebuild"
        before[f"{name}.eml"] = eml.read_bytes()
    exp_before: dict[str, bytes] = {}
    for name in REVIEWER_ADVERSARIAL_NAMES:
        for jf in (ADV / "expected").glob("*.json"):
            data = json.loads(jf.read_text(encoding="utf-8"))
            if data.get("name") == name:
                exp_before[f"{name}"] = jf.read_bytes()
                break

    # run the builder against the temp copy (FIXTURES_ROOT override)
    env = {k: v for k, v in __import__("os").environ.items()}
    env["FIXTURES_ROOT"] = str(tmp_fixtures)
    result = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.build_fixtures"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
        env=env,
    )
    assert result.returncode == 0, (
        f"build_fixtures failed: {result.stderr or result.stdout}")

    # reviewer fixtures in the temp copy must be byte-identical after rebuild
    for name in REVIEWER_ADVERSARIAL_NAMES:
        after = (tmp_adv / f"{name}.eml").read_bytes()
        assert after == before[f"{name}.eml"], (
            f"{name}.eml was modified by the rebuild (R3: must be preserved)")
    for name, blob in exp_before.items():
        for jf in (tmp_adv / "expected").glob("*.json"):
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
    the reviewer + builder set (14 = 8 builder + 6 reviewer)."""
    total = len(list(ADV.glob("*.eml")))
    assert total >= 14, f"expected >=14 adversarial .eml, got {total}"
    golden_total = len(list(GOLDEN.glob("*.eml")))
    assert golden_total >= 12, f"expected >=12 golden .eml, got {golden_total}"


def test_build_eml_is_deterministic():
    """Finding 4: two builds of the same email must produce byte-identical
    output, so the email_id (sha256 of the bytes) is stable across runs and
    the committed fixtures never churn from a rebuild."""
    from tests.eml_builder import build_eml, png_bytes

    raw1 = build_eml(
        subject="Determinism test",
        from_addr="Jane <jane@example.com.au>",
        body_text="Body with an attachment.\n",
        attachments=[("p.png", "image/png", png_bytes(40, 40, (10, 20, 30)))],
    )
    raw2 = build_eml(
        subject="Determinism test",
        from_addr="Jane <jane@example.com.au>",
        body_text="Body with an attachment.\n",
        attachments=[("p.png", "image/png", png_bytes(40, 40, (10, 20, 30)))],
    )
    assert raw1 == raw2, (
        "build_eml is not deterministic — identical inputs produced different "
        "bytes (MIME boundary churn, finding 4)")
    assert hashlib.sha256(raw1).hexdigest()[:16] == \
           hashlib.sha256(raw2).hexdigest()[:16]


def test_suite_does_not_dirty_committed_fixtures(tmp_path):
    """Finding 4: running the builder (as the preserve test does) must not
    rewrite committed fixtures. The committed tree stays clean because the
    builder runs against a temp copy and is deterministic anyway. This test
    guards the committed email_ids directly: a rebuild into a temp tree must
    reproduce the *same* email_ids as the committed expected/ files, proving
    the committed fixtures are the deterministic output of the builder and
    won't churn on the next rebuild."""
    committed_eml_ids: dict[str, str] = {}
    for eml in list(GOLDEN.glob("*.eml")) + list(ADV.glob("*.eml")):
        committed_eml_ids[eml.name] = hashlib.sha256(eml.read_bytes()).hexdigest()[:16]

    # rebuild into a temp copy and compare email_ids
    tmp_fixtures = tmp_path / "fixtures"
    shutil.copytree(ROOT / "tests" / "fixtures", tmp_fixtures)
    env = {k: v for k, v in __import__("os").environ.items()}
    env["FIXTURES_ROOT"] = str(tmp_fixtures)
    result = subprocess.run(
        [sys.executable, "-m", "tests.fixtures.build_fixtures"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
        env=env,
    )
    assert result.returncode == 0, (
        f"build_fixtures failed: {result.stderr or result.stdout}")

    mismatches: list[str] = []
    for eml in list((tmp_fixtures / "golden").glob("*.eml")) + \
            list((tmp_fixtures / "adversarial").glob("*.eml")):
        # only compare builder-owned names; reviewer fixtures are not regenerated
        new_id = hashlib.sha256(eml.read_bytes()).hexdigest()[:16]
        committed = committed_eml_ids.get(eml.name)
        if committed is None:
            continue  # reviewer fixture copied in, not builder-owned
        if new_id != committed:
            mismatches.append(f"{eml.name}: committed={committed} rebuilt={new_id}")
    assert not mismatches, (
        "rebuild produced different email_ids than the committed fixtures "
        f"(finding 4): {mismatches[:5]}")
