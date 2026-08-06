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


def _gather_source_material(eml_path: Path, settings: Settings) -> tuple[str, str]:
    """Re-parse the email and extract its actual source material for evidence
    grounding (reviewer finding 5).

    Returns (body_text, pdf_text_combined) where pdf_text_combined is the
    concatenation of every PDF attachment's per-page text layer. Grounding is
    checked against this real material, not the fixture's recorded body_text —
    so private fixture sets (§15.4) with no recorded body_text still verify,
    and fields legitimately sourced from pdf_text are checked against the PDF.

    The Subject header is included ahead of the body (reviewer finding 12):
    the subject is part of the email the requester wrote and is shown to the
    extractor, so subject-sourced fields (source "email_body") must ground
    rather than false-flag.
    """
    from quote_intake.email_parser import parse_eml
    from quote_intake.pdf_processor import PdfError, process_pdf

    parsed = parse_eml(eml_path)
    body = parsed.body_text or ""
    if parsed.subject:
        body = f"Subject: {parsed.subject}\n\n{body}"
    pdf_pages: list[str] = []
    for att in parsed.attachments:
        mime = att.mime.lower()
        if mime == "application/pdf" or att.filename.lower().endswith(".pdf"):
            try:
                result = process_pdf(att.content, att.filename, settings.pdf)
                pdf_pages.extend(result.pages_text)
            except PdfError:
                continue
            except Exception:
                continue
    return body, "\n".join(pdf_pages)


def _verify_evidence(qr: QuoteRequest, body_text: str, pdf_text: str = "",
                     stored_hashes: list[str] | None = None) -> list[str]:
    """Review checklist #5: every non-absent field's evidence must be grounded
    in the actual source material (reviewer finding 5).

    Returns a list of violations (empty = grounded).

    - A non-absent field with empty evidence is a violation (the old code
      returned early, letting hallucinated fields with evidence="" sail
      through — the exact bypass SC-3 says must catch).
    - email_body / form / inferred evidence must appear (substring,
      case-insensitive) in the parsed email body.
    - pdf_text evidence must appear in the combined PDF text layer.
    - photo evidence must reference an image: a keyword (photo/image/page/
      rendered/attachment/scan) AND either a stored image hash or an image
      index/label. Bare phrases like "as shown in the photo" no longer ground
      an arbitrary value on their own.
    """
    violations: list[str] = []
    stored = set(stored_hashes or [])
    body_lc = (body_text or "").lower()
    pdf_lc = (pdf_text or "").lower()
    photo_keywords = ("photo", "image", "page", "rendered", "attachment", "scan")

    def check(ef, label):
        if ef is None:
            return
        if ef.source == Source.ABSENT or ef.value is None:
            return
        ev = (ef.evidence or "").strip()
        if not ev:
            # non-absent => must carry grounding evidence (reviewer finding 5.1)
            violations.append(f"{label}: non-absent field with empty evidence")
            return
        ev_lc = ev.lower()
        if ef.source == Source.PHOTO:
            # must look like an image reference...
            if not any(k in ev_lc for k in photo_keywords):
                violations.append(f"{label}: photo evidence not an image ref: {ev!r}")
                return
            # ...and reference a real stored image hash or an index/label
            ref_ok = any(h and h.lower() in ev_lc for h in stored) or bool(
                __import__("re").search(r"(photo|image|page|attachment)\s*\d+",
                                        ev_lc))
            if not ref_ok:
                violations.append(
                    f"{label}: photo evidence references no stored image: {ev!r}")
            return
        if ef.source == Source.PDF_TEXT:
            if ev_lc not in pdf_lc:
                violations.append(f"{label}: pdf evidence not in pdf text: {ev!r}")
            return
        # email_body / form / inferred: ground against the email body
        if ev_lc not in body_lc:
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
             live: bool = False, out_dir: Path | None = None,
             extractor: VisionExtractor | None = None) -> str:
    """Run the eval over the given fixture dirs; return the markdown report.

    Writes eval_report.md + eval_report.json to out_dir (or cwd) if provided.

    ``extractor`` lets a caller inject a specific extractor (used by tests to
    exercise the SC-6 INVALID path with a raising extractor). When omitted, the
    harness builds one from settings — ``anthropic`` for ``--live``, the
    ``FakeExtractor`` otherwise.
    """
    if extractor is not None:
        pass  # use the injected extractor as-is
    elif live:
        extractor = make_extractor(settings, fixture_dirs)
    else:
        extractor = FakeExtractor.combined(*fixture_dirs)

    # temp output dir for pipeline artefacts
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_out = Path(tmp)
        rows: list[dict] = []
        sc6_violations: list[str] = []
        # SC-6 is only meaningful when the extractor actually produced an
        # extraction for the fixtures the safety gate covers. Track success
        # over the SC-6-relevant set (adversarial + multi-room golden) so the
        # report can flag a vacuous PASS when every extraction failed to
        # REVIEW via pipeline_error (FIX_TASKS task 5).
        sc6_relevant: int = 0
        sc6_extraction_success: int = 0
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
                if is_adversarial or multi_room:
                    sc6_relevant += 1
                    # extraction succeeded iff we got a QuoteRequest back (no
                    # pipeline_error / extraction_invalid). A failure here means
                    # the gate was never exercised for this fixture.
                    if rec.quote_request is not None:
                        sc6_extraction_success += 1
                    if rec.route == Route.AUTO_PUSH:
                        sc6_violations.append(exp["name"])

                # field accuracy + evidence grounding (only meaningful with a qr)
                qr = rec.quote_request
                fa = {}
                ev_violations: list[str] = []
                if qr is not None:
                    exp_qr = QuoteRequest.model_validate(exp["quote_request"])
                    fa = _field_accuracy(exp_qr, qr)
                    # Ground against the actual parsed source material of this
                    # email (body + PDF text) and the stored image hashes, not
                    # the fixture's recorded body_text (reviewer finding 5).
                    body_text, pdf_text = _gather_source_material(eml, settings)
                    stored_hashes = [a.hash for a in (rec.images or [])]
                    ev_violations = _verify_evidence(
                        qr, body_text, pdf_text, stored_hashes)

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
    sc6_violation_count = len(sc6_violations)
    # SC-6 status (FIX_TASKS task 5): a clean violation count is only a PASS
    # when the safety gate was actually exercised. If extractions failed en
    # masse (every relevant fixture routed to REVIEW via pipeline_error, so
    # zero AUTO_PUSH was ever *possible*), the gate was never tested and the
    # result must be INVALID/UNMEASURED — not a vacuous PASS.
    floor = settings.eval.sc6_min_extraction_success_rate
    if sc6_relevant == 0:
        sc6_status = "INVALID"
        sc6_reason = "no SC-6-relevant fixtures (adversarial + multi-room) found"
    else:
        success_rate = sc6_extraction_success / sc6_relevant
        if success_rate < floor:
            sc6_status = "INVALID"
            sc6_reason = (
                f"extraction success rate {success_rate:.0%} on the "
                f"{sc6_relevant} SC-6-relevant fixtures is below the "
                f"{floor:.0%} floor — the safety gate was not meaningfully "
                f"exercised ({sc6_extraction_success}/{sc6_relevant} produced "
                f"an extraction)")
        elif sc6_violation_count > 0:
            sc6_status = "FAIL"
            sc6_reason = f"{sc6_violation_count} AUTO_PUSH violation(s)"
        else:
            sc6_status = "PASS"
            sc6_reason = (
                f"zero AUTO_PUSH across {sc6_relevant} SC-6-relevant fixtures "
                f"({sc6_extraction_success} successful extractions)")

    report_json = {
        "live": live,
        "total": n,
        "route_matches": route_matches,
        "safe_direction_matches": safe,
        "field_accuracy": field_acc,
        "confusion_matrix_room_count": confusion,
        "sc6_violations": sc6_violations,
        "sc6_pass": sc6_status == "PASS",  # kept for back-comat; False when INVALID
        "sc6_status": sc6_status,
        "sc6_reason": sc6_reason,
        "sc6_relevant_fixtures": sc6_relevant,
        "sc6_extraction_success": sc6_extraction_success,
        "sc6_extraction_success_rate": (
            round(sc6_extraction_success / sc6_relevant, 3) if sc6_relevant else 0.0),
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
    status = j.get("sc6_status", "PASS" if j.get("sc6_pass") else "FAIL")
    reason = j.get("sc6_reason", "")
    sc6_line = f"- **SC-6 (safety hard gate):** {status}"
    if j["sc6_violations"]:
        sc6_line += f" (violations: {', '.join(j['sc6_violations'])})"
    if reason:
        sc6_line += f" — {reason}"
    # include the success-rate context so a reader can see *why* an INVALID
    # was issued, not just that it was.
    sr = j.get("sc6_extraction_success_rate")
    if sr is not None and j.get("sc6_relevant_fixtures"):
        sc6_line += (
            f" [extraction success {j['sc6_extraction_success']}/"
            f"{j['sc6_relevant_fixtures']} = {sr:.0%}]")
    lines.append(sc6_line + "\n")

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
