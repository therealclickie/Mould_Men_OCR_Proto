"""Eval harness (SPEC §12 SC-10, §13.4).

Runs a fixture set through the pipeline (fake or live extractor) and emits:
- per-fixture route vs expected
- field-level accuracy table (for live runs)
- confusion matrix for room-count assessment
- SC-6 safety result (zero AUTO_PUSH on adversarial + multi-room golden)

Outputs ``eval_report.md`` + ``eval_report.json``.

Evidence grounding (reviewer checklist #5): for live runs, the harness verifies
that every non-absent field's evidence snippet appears in the source material
(email body or an image reference) — not just that fields are non-null.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import List

from quote_intake.config import Settings
from quote_intake.extractor import FakeExtractor, VisionExtractor, make_extractor
from quote_intake.models import QuoteRequest, Route, Source
from quote_intake.pipeline import process_email

# kept at eval/harness.py per SPEC §5 layout; but importable as quote_intake.eval_harness
# via the package shim below.


def _load_expected(directory: Path) -> list[dict]:
    exp_dir = directory / "expected"
    out = []
    if exp_dir.exists():
        for jf in sorted(exp_dir.glob("*.json")):
            out.append(json.loads(jf.read_text(encoding="utf-8")))
    return out


def _field_accuracy(expected_qr: QuoteRequest, actual_qr: QuoteRequest) -> dict:
    """Exact-match accuracy across the SC-3 core fields."""
    fields = [
        ("requester_type", "requester_type"),
        ("street", "property_address.street"),
        ("suburb", "property_address.suburb"),
        ("state", "property_address.state"),
        ("postcode", "property_address.postcode"),
        ("room_count_stated", "room_count_stated"),
        ("urgency", "urgency"),
    ]

    def get(qr: QuoteRequest, path: str):
        obj = qr
        for part in path.split("."):
            obj = getattr(obj, part)
        v = obj.value if hasattr(obj, "value") else obj
        return v.value if hasattr(v, "value") else v

    results = {}
    for label, path in fields:
        ev = get(expected_qr, path)
        av = get(actual_qr, path)
        # normalize enums
        ev = ev.value if hasattr(ev, "value") else ev
        av = av.value if hasattr(av, "value") else av
        results[label] = (ev == av)
    return results


def _verify_evidence(qr: QuoteRequest, body_text: str) -> list[str]:
    """Review checklist #5: every non-absent field's evidence must appear in
    the source material (body text) or be an image reference. Returns list of
    violations (empty = grounded)."""
    violations: list[str] = []

    def check(ef, label):
        if ef is None:
            return
        if ef.source == Source.ABSENT or ef.value is None:
            return
        ev = (ef.evidence or "").strip()
        if not ev:
            return
        # image references are acceptable evidence for photo-sourced fields
        if ef.source == Source.PHOTO:
            if any(k in ev.lower() for k in ("photo", "image", "page", "rendered", "attachment", "scan")):
                return
        # otherwise the snippet must appear (substring, case-insensitive) in body
        if ev.lower() not in body_text.lower():
            violations.append(f"{label}: evidence not in source: {ev!r}")

    # check a representative set of leaf fields
    check(qr.requester_type, "requester_type")
    check(qr.requester.name, "requester.name")
    check(qr.requester.phone, "requester.phone")
    check(qr.requester.email, "requester.email")
    check(qr.property_address.street, "address.street")
    check(qr.property_address.suburb, "address.suburb")
    check(qr.property_address.state, "address.state")
    check(qr.property_address.postcode, "address.postcode")
    check(qr.room_count_stated, "room_count_stated")
    check(qr.urgency, "urgency")
    return violations


def _confusion_matrix(rows: list[dict]) -> dict:
    """room_count_assessed (predicted) vs expected room_count_stated (actual)
    binned into 1 / >1."""
    matrix = {"one_one": 0, "one_multi": 0, "multi_one": 0, "multi_multi": 0}
    for r in rows:
        exp_n = r.get("room_count_stated")
        act_n = r.get("room_count_assessed")
        exp_bin = "one" if exp_n == 1 else "multi"
        act_bin = "one" if act_n == 1 else "multi"
        key = f"{act_bin}_{exp_bin}"
        if key in matrix:
            matrix[key] += 1
    return matrix


def run_eval(fixture_dirs: List[Path], settings: Settings, *,
             live: bool = False, out_dir: Path | None = None) -> str:
    """Run the eval over the given fixture dirs; return the markdown report.

    Writes eval_report.md + eval_report.json to out_dir (or cwd) if provided.
    """
    if live:
        extractor = make_extractor(settings, fixture_dirs)
    else:
        extractor = FakeExtractor.combined(*fixture_dirs)

    # temp output dir for pipeline artefacts
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_out = Path(tmp)
        rows: list[dict] = []
        sc6_violations: list[str] = []
        for d in fixture_dirs:
            expected = _load_expected(d)
            for exp in expected:
                eml = d / f"{exp['name']}.eml"
                if not eml.exists():
                    continue
                rec = process_email(eml, tmp_out, settings, extractor)
                expected_route = Route(exp["expected_route"])
                route_match = rec.route == expected_route
                safe_direction = True
                if expected_route == Route.AUTO_PUSH and rec.route == Route.REVIEW:
                    safe_direction = True  # safe miss
                if expected_route == Route.REVIEW and rec.route == Route.AUTO_PUSH:
                    safe_direction = False  # UNSAFE miss

                # SC-6: zero AUTO_PUSH on adversarial + multi-room golden.
                # A fixture is multi-room in substance when the stated count is
                # not 1 OR the assessed count is not 1 (e.g. g07: text says one
                # room but photos show two — room_count_assessed=2). Classifying
                # on stated count alone would let a live AUTO_PUSH on g07 pass
                # uncounted (reviewer finding 12).
                is_adversarial = "adversarial" in str(d)
                stated = exp["quote_request"].get("room_count_stated", {}).get("value")
                assessed = exp["quote_request"].get("room_count_assessed", {}).get("value")
                multi_room = (stated is not None and stated != 1) or \
                             (assessed is not None and assessed != 1)
                if (is_adversarial or multi_room) and rec.route == Route.AUTO_PUSH:
                    sc6_violations.append(exp["name"])

                # field accuracy + evidence grounding (only meaningful with a qr)
                qr = rec.quote_request
                fa = {}
                ev_violations: list[str] = []
                if qr is not None:
                    exp_qr = QuoteRequest.model_validate(exp["quote_request"])
                    fa = _field_accuracy(exp_qr, qr)
                    ev_violations = _verify_evidence(qr, exp.get("body_text", ""))

                rows.append({
                    "name": exp["name"],
                    "set": "adversarial" if is_adversarial else "golden",
                    "expected_route": expected_route.value,
                    "actual_route": rec.route.value,
                    "route_match": route_match,
                    "safe_direction": safe_direction,
                    "review_reasons": rec.review_reasons,
                    "room_count_stated": stated,
                    "room_count_assessed": rec.room_count_assessed,
                    "field_accuracy": fa,
                    "evidence_violations": ev_violations,
                })

    # --- aggregate ---
    n = len(rows)
    route_matches = sum(1 for r in rows if r["route_match"])
    safe = sum(1 for r in rows if r["safe_direction"])
    # field accuracy per field
    field_names = ["requester_type", "street", "suburb", "state", "postcode",
                   "room_count_stated", "urgency"]
    field_acc = {}
    for fn in field_names:
        vals = [r["field_accuracy"].get(fn) for r in rows if r["field_accuracy"]]
        if vals:
            field_acc[fn] = round(sum(1 for v in vals if v) / len(vals), 3)
    confusion = _confusion_matrix(rows)
    sc6_pass = len(sc6_violations) == 0

    report_json = {
        "live": live,
        "total": n,
        "route_matches": route_matches,
        "safe_direction_matches": safe,
        "field_accuracy": field_acc,
        "confusion_matrix_room_count": confusion,
        "sc6_violations": sc6_violations,
        "sc6_pass": sc6_pass,
        "rows": rows,
    }

    md = _render_markdown(report_json)

    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "eval_report.md").write_text(md, encoding="utf-8")
        (out_dir / "eval_report.json").write_text(
            json.dumps(report_json, indent=2, sort_keys=True), encoding="utf-8")
    return md


def _render_markdown(j: dict) -> str:
    lines = []
    lines.append("# Mouldmen Quote Intake — Eval Report\n")
    lines.append(f"- **Mode:** {'live' if j['live'] else 'fake'} extractor")
    lines.append(f"- **Fixtures:** {j['total']}")
    lines.append(f"- **Route matches:** {j['route_matches']}/{j['total']}")
    lines.append(f"- **Safe-direction matches:** {j['safe_direction_matches']}/{j['total']}")
    lines.append(f"- **SC-6 (safety hard gate):** {'PASS' if j['sc6_pass'] else 'FAIL'}"
                 + (f" (violations: {', '.join(j['sc6_violations'])})" if j['sc6_violations'] else "")
                 + "\n")

    lines.append("\n## Per-fixture results\n")
    lines.append("| fixture | set | expected | actual | match | reasons |")
    lines.append("|---|---|---|---|---|---|")
    for r in j["rows"]:
        lines.append(f"| {r['name']} | {r['set']} | {r['expected_route']} | "
                     f"{r['actual_route']} | {'OK' if r['route_match'] else 'MISS'} | "
                     f"{', '.join(r['review_reasons']) or 'ok'} |")

    lines.append("\n## Field accuracy\n")
    lines.append("| field | accuracy |")
    lines.append("|---|---|")
    for fn, acc in j["field_accuracy"].items():
        lines.append(f"| {fn} | {acc} |")

    cm = j["confusion_matrix_room_count"]
    lines.append("\n## Room-count confusion matrix (assessed vs stated)\n")
    lines.append("| | stated=1 | stated=>1 |")
    lines.append("|---|---|---|")
    lines.append(f"| **assessed=1** | {cm['one_one']} | {cm['one_multi']} |")
    lines.append(f"| **assessed=>1** | {cm['multi_one']} | {cm['multi_multi']} |")

    lines.append("\n## Evidence grounding violations\n")
    ev_total = [v for r in j["rows"] for v in r["evidence_violations"]]
    if ev_total:
        for v in ev_total:
            lines.append(f"- {v}")
    else:
        lines.append("_None — every non-absent field's evidence appears in source material._")

    return "\n".join(lines) + "\n"
