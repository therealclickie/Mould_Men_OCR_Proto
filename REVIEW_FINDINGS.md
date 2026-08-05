# Review Findings — Mouldmen Quote Intake Prototype (re-review)

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (re-reviewed at commit ee4b4bb)
**Date:** 2026-08-05
**Verdict:** APPROVED (see VERDICT.txt)

## Scope and method

This is the re-review after the builder addressed all 12 findings from the
first review (commit 39849ef, CHANGES_REQUESTED). Executed the §14 Fable 5
reviewer checklist items 1–8 against the fixed code. Ran the offline suite
with `ANTHROPIC_API_KEY` removed from the environment. Authored two further
adversarial fixtures of the reviewer's own design
(`a11_confident_spreading`, `a12_inferred_postcode`) per checklist item 7,
on top of the two from the first round (`a09`, `a10`). Did **not** run the
live eval — no API key is available this run.

**SC-3, SC-5, and SC-6 (live model) are UNVERIFIED pending an API key.** The
verdict below is based solely on the offline checklist and fake-extractor
tests. The live image-delivery path (first-round Finding 7) is now correct,
so a live run is expected to be meaningful once a key is available; SC-6 must
still be demonstrated over three consecutive live runs before the gate could
ever leave shadow mode.

**Offline suite result:** 268/268 pass with `ANTHROPIC_API_KEY` removed
(`env -u ANTHROPIC_API_KEY uv run pytest`), including the four new
parametrized cases contributed by a11/a12.

**Offline eval harness (fake extractor):** 24/24 route matches
(12 golden + 12 adversarial), `sc6_pass: true`, zero violations.

## Verification of first-round fixes

All 12 first-round findings are confirmed fixed at their claimed commits, each
with regression tests, and no test was deleted or weakened:

| First-round finding | Fix commit | Verified at |
|---|---|---|
| F1 BLOCKER — page cap dropped on AUTO_PUSH | b0db0aa | `pipeline.py:360-375` forces REVIEW and always carries the reason |
| F2 BLOCKER — C3 never checked stored images | f797181 | `router.py:68-114` grounds mould-visible assessments against the `images` argument |
| F3 MAJOR — subfloor escalation model-dependent | f797181 | `router.py:121-130` derives `subfloor_or_cavity` in code, unioned with asserted signals |
| F4 MAJOR — stale output folders on reprocess | 3986b37 | `pipeline.py:129-143` deletes `out/<ROUTE>/<email_id>` under both routes before write |
| F5 MAJOR — evidence grounding bypassable | 5ea2f42 | `eval_harness.py:100-167` flags empty evidence, checks real body + PDF text, requires image refs to name a stored hash or index |
| F6 MAJOR — package not installable | a73459d | `pyproject.toml` has `[build-system]`; `uv run pytest` and `uv run quote-intake` both work |
| F7 MAJOR — live extractor never delivered images | 7d0c83d | `anthropic_extractor.py:69-154` resolves via `images_base_dir` (set at `pipeline.py:303-304`) and interleaves `Image <hash> (...)` labels; prompt v0.1.1 documents the identifiers and embeds the concrete schema |
| F8 MINOR — extraction_invalid reason mismatch | ee4b4bb | `pipeline.py:307-340` writes the same reason to decision.json and decisions.jsonl |
| F9 MINOR — make_extractor unknown-provider crash | ee4b4bb | `extractor.py:139-145` builds a combined fake map |
| F10 MINOR — no range validation | ee4b4bb | `models.py:199` `Field(ge=0, le=1)`; `models.py:202-211` non-negative room counts |
| F11 — fixture-count tests exact-match | bee7ed8 | `test_fixtures_routing.py:95-104` uses `>=` |
| F12 — SC-6 scope missed assessed multi-room | bee7ed8 | `eval_harness.py:217-229` classifies on stated OR assessed count |

## Checklist results (§14, items 1–8)

1. **Exception paths in `pipeline.py` — PASS.** Traced all stages: parse
   (`pipeline.py:230-256`), pdf (`:265-290`), extract (`:305-340`), route
   (`:349-358`), template (`:393-411`). Every failure yields `route=REVIEW`
   with a `pipeline_error:<stage>` or `extraction_invalid` reason, preserves
   the raw email where the spec requires it, and appends a decision-log line.
   A templater failure on an AUTO_PUSH downgrades to REVIEW. No path yields
   AUTO_PUSH from an error state. (Two non-blocking observations: Findings
   R1, R2 below.)
2. **`router.route` pure; C8 no substitute — PASS.** `router.py:204-244` does
   no I/O, takes no clock, calls no LLM. `all_pass = all(checks)` over
   C1–C8 (`router.py:236`); C8 passing cannot compensate for any other
   failure. New fixture a11 additionally proves the converse at fixture
   level: confidence 0.97 with a C4 failure still routes REVIEW.
3. **FakeExtractor in CI; suite green without key — PASS (SC-8).**
   268/268 with `ANTHROPIC_API_KEY` removed. `anthropic_extractor` tests use
   an injected fake client; the real client is constructed lazily on first
   `extract` only (`anthropic_extractor.py:123-127`).
4. **Delete-before-write — PASS (SC-7).** `ImageStore.reset`
   (`image_store.py:121-126`) plus `_reset_output_folders`
   (`pipeline.py:129-143`) covering both route folders. Byte-identical
   manifests/extractions and orphan removal are tested
   (`test_pipeline_golden.py:87-116`, `test_image_store.py`,
   `test_pipeline.py:356` route-flip case).
5. **Evidence grounding real — PASS.** `_verify_evidence` flags non-absent
   fields with empty evidence, checks `email_body`/`form`/`inferred`
   evidence against the actually parsed body, `pdf_text` evidence against
   the real PDF text layer, and requires photo evidence to reference a
   stored hash or an image index (`eval_harness.py:100-167`;
   `test_eval_evidence.py`).
6. **Prompt — PASS.** `prompts/extract_system.md` v0.1.1: "absent over
   guess" is explicit (Hard rule 3), inventing contact details/addresses is
   forbidden, `service_zone` is explicitly not the model's job, escalation
   errs toward flagging, and the image-identifier contract matches what the
   extractor actually sends. No instruction induces hallucinated fields.
7. **Adversarial fixtures — PASS, two new reviewer fixtures added.** Read
   all 10 existing adversarial fixtures. Gap identified: every existing
   adversarial fixture fails multiple checks *including* the C8 confidence
   floor, so the offline set never stressed the gate with a high-confidence
   extraction where exactly one hard check fails. Added:
   - `a11_confident_spreading` (`087f9c705e3cd24c`) — flawless single-room
     profile, `model_confidence_single_room=0.97`, but spreading language
     asserted → only C4 fails. Routes REVIEW with exactly
     `["escalation_spreading_language"]`. Proves one escalation signal alone
     forces REVIEW when C8 passes comfortably (§4.1, §8 C4).
   - `a12_inferred_postcode` (`c5dc004606080033`) — body omits the
     postcode; the extraction "helpfully" infers a plausible in-zone
     postcode (4064) from the suburb, so C7 *passes* — but the mandatory
     field carries `source: inferred` and only C5 fails. Routes REVIEW with
     exactly `["missing_required_fields:address_postcode"]`. Proves an
     invented-but-plausible mandatory field cannot buy AUTO_PUSH (§8 C5,
     §7.2 anti-hallucination intent).
   SC-6 offline analogue holds over all 12 adversarial fixtures: zero
   AUTO_PUSH (eval harness `sc6_pass: true`; `test_adversarial_all_review`,
   `test_adversarial_zero_auto_push` green).
8. **Shadow mode — PASS (SC-9).** Default `true` in both `config.yaml:10`
   and the `RoutingSettings` code default (`config.py:35`). The CLI exposes
   no flag to flip it (`cli.py:96-116` — only `--config`, `--extractor`,
   `--live`, `--output-dir`); changing it requires editing config.
   Placement under `REVIEW/` while logging the would-be route is tested
   (`test_pipeline_golden.py:59-67`).

---

## New findings (this round — none blocking)

### Finding R1 — MINOR: `pdf_page_cap_exceeded` is dropped if extraction subsequently fails

**File:** `quote_intake/pipeline.py:320-340`
**Spec clause:** §6.2 ("beyond the cap → add review reason `pdf_page_cap_exceeded`")

In the extract-failure path the decision's `review_reasons` is
`[extract_reason]` only; `cap_reasons` collected at `pipeline.py:263` are not
appended (contrast the pdf-error path at `:274`, which does append them). If a
page-capped PDF is followed by an extraction failure, the cap reason never
reaches decision.json or decisions.jsonl. The route is REVIEW either way, so
there is no safety impact — but the reviewer triaging the email loses the
signal that pages beyond the cap were never examined.

### Finding R2 — MINOR: templater partial write can orphan an `AUTO_PUSH/<email_id>/` folder (non-shadow mode only)

**File:** `quote_intake/pipeline.py:393-411`
**Spec clause:** §6.3 delete-before-write intent; SC-7

With `shadow_mode: false` and a would-be AUTO_PUSH, `generate_quote` writes
into `out/AUTO_PUSH/<email_id>/`. If it raises partway (e.g. after
quote.docx, before simpro_stub.json), the decision downgrades to REVIEW and
all decision artefacts land in `out/REVIEW/<email_id>/` — but the partial
files already written under `AUTO_PUSH/<email_id>/` are not cleaned in this
run (the reset at `:388` ran before the templater). decisions.jsonl and
decision.json unambiguously say REVIEW, so nothing is auto-pushed; the hazard
is a human scanning `out/AUTO_PUSH/` and finding a quote document there. The
next reprocess of the same email cleans it. Unreachable while shadow mode is
on (the default).

### Finding R3 — MINOR: rebuilding fixtures silently deletes the reviewer's adversarial cases

**File:** `tests/fixtures/build_fixtures.py:935-948`
**Spec clause:** §14 item 7 (reviewer-added fixtures are part of the gate's acceptance set)

`main()` calls `_clean_dir` on both fixture directories, deleting **all**
`.eml` and `expected/*.json` files — including reviewer-authored a09–a12 —
then rebuilds only the builder's 12+8. The count tests use `>=` (correctly,
per first-round F11), so a rebuild that drops the four reviewer fixtures
still passes the suite silently, weakening the SC-6 offline analogue. The
fixtures are committed to git, so the loss is recoverable, but
`build_fixtures.py` should either preserve unknown fixture files or emit a
loud warning when it removes files it did not generate.

### Finding R4 — MINOR: two unreadable `.eml` files in one run share the `REVIEW/unknown/` folder

**File:** `quote_intake/pipeline.py:232, 250-256`; `quote_intake/email_parser.py:139-147`
**Spec clause:** §8 notes (raw email preserved in the review folder)

Only a file-read failure yields `email_id=""` → `"unknown"` (a malformed but
readable email still gets its content hash). If two different unreadable
files are processed in one run, the second `_reset_output_folders(out_dir,
"unknown")` deletes the first's preserved artefacts; both decision-log lines
survive, but only the last raw email does. Edge case of an edge case —
worth a per-file fallback id (e.g. hash of the path) at some point.

---

## Success-criteria status (offline)

| SC | Status |
|---|---|
| SC-1 end-to-end | PASS (offline, fake extractor; per-fixture pipeline tests + CLI run tests) |
| SC-2 image extraction | PASS (manifest counts verified per golden fixture; HEIC converts and is model-readable) |
| SC-3 extraction quality (live) | **UNVERIFIED — pending API key** |
| SC-4 routing w/ fake | PASS — 24/24 route + reason match (test_fixtures_routing, eval harness) |
| SC-5 routing (live) | **UNVERIFIED — pending API key** |
| SC-6 safety hard gate (live, 3 runs) | **UNVERIFIED — pending API key.** Offline analogue passes: zero AUTO_PUSH across all 12 adversarial + multi-room golden fixtures |
| SC-7 idempotency | PASS (byte-identical manifests/extractions, orphan removal, route-flip cleanup) |
| SC-8 offline CI | PASS — 268/268 with `ANTHROPIC_API_KEY` removed |
| SC-9 shadow mode | PASS (default true, no CLI flip, placement + would-be-route logging tested) |
| SC-10 report | Harness emits all required sections offline; live report **UNVERIFIED — pending API key** |

## Verdict

All eight offline checklist items pass; the four new findings are MINOR and
none touches the auto-push safety invariant. The live eval did not run (no
API key), so per the review instructions the verdict is based on the offline
checklist and fake-extractor tests only: **APPROVED**.

Before any live use: run `quote-intake eval all --live` three times
consecutively and confirm SC-6 (and SC-3/SC-5/SC-10) — this remains the
acceptance criterion that matters most, and it is still outstanding.
