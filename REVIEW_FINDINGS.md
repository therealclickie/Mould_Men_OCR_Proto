# Review Findings — Mouldmen Quote Intake Prototype

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (reviewed at commit dbc5a39)
**Date:** 2026-08-05
**Verdict:** CHANGES_REQUESTED (see VERDICT.txt)

## Scope and method

Executed the §14 Fable 5 reviewer checklist items 1–8 against the full
`quote_intake` package and test suite. Ran the offline suite with
`ANTHROPIC_API_KEY` removed from the environment. Authored two new adversarial
fixtures (`a09_hallucinated_photos`, `a10_subfloor_single_room`) per checklist
item 7 and ran the suite against them. Did **not** run the live eval — no API
key is available this run.

**SC-3, SC-5, and SC-6 (live model) are UNVERIFIED pending an API key.** The
verdict below is based solely on the offline checklist and fake-extractor
tests. Note that SC-6 could not have passed anyway: its offline analogue
already fails against the reviewer fixtures (see Finding 2 and 3), and the
live extractor cannot currently deliver images to the model at all (Finding 7).

**Offline suite result (builder's fixtures only, before reviewer fixtures):**
229/229 pass with no `ANTHROPIC_API_KEY` in the environment, via
`uv run python -m pytest` (see Finding 6 for why `uv run pytest` fails).

**Offline suite result (after adding the two reviewer fixtures):**
8 failed, 225 passed. All 8 failures are direct demonstrations of Findings
2, 3, and 11 — both reviewer fixtures route `AUTO_PUSH` through the current
gate, and the builder's own SC-6 offline tests
(`test_sc6_passes_with_fake`, `test_adversarial_zero_auto_push`,
`test_adversarial_all_review`) correctly detect the safety violations.

---

## Finding 1 — BLOCKER: `pdf_page_cap_exceeded` is silently dropped when the route is AUTO_PUSH

**File:** `quote_intake/pipeline.py:317-319`
**Spec violated:** §6.2 ("beyond the cap → add review reason
`pdf_page_cap_exceeded`"), §4.2 ("Default is REVIEW"), §4.3 (false auto-pushes
"structurally impossible").

```python
if cap_reasons and decision.route == Route.REVIEW:
    decision.review_reasons.extend(cap_reasons)
```

The page-cap reason is appended **only** when the route is already REVIEW. If a
PDF exceeds `pdf.max_pages`, the pages beyond the cap are never rendered and
never shown to the model — yet if the extraction from the visible pages passes
C1–C8, the email is granted `AUTO_PUSH` and the cap reason vanishes from both
`decision.json` and `decisions.jsonl`.

**Empirically confirmed:** a 4-page PDF with `max_pages=2` and an
otherwise-passing extraction produced `route=AUTO_PUSH, reasons=[]`. Pages 3–4
were unexamined evidence; they could contain the second room.

This is exactly the class of failure §4 forbids: a state in which evidence was
flagged for review is resolved in the AUTO_PUSH direction. It also corrupts the
shadow-mode agreement data (the logged would-be route claims AUTO_PUSH on
partially-examined input). Fix: a truncated PDF must fail the gate — treat
`page_cap_exceeded` as a routing failure, not a decoration on REVIEW.

## Finding 2 — BLOCKER: router ignores its `images` argument; hallucinated `photo_assessment` satisfies C3 with zero stored images

**File:** `quote_intake/router.py:67-96, 163` (the `images` parameter is never
read)
**Spec violated:** §8 C3 ("≥1 photo with `mould_visible`"), §4.1 ("Confidence
is derived, not asserted — the LLM's self-report is never sufficient on its own
to grant AUTO_PUSH"), SC-6.
**Demonstrated by:** `tests/fixtures/adversarial/a09_hallucinated_photos.eml`
(reviewer fixture).

C3 evaluates `q.photo_assessment` — a list the LLM asserts — and never
cross-checks it against the `images: list[ImageAsset]` the pipeline actually
stored. The signature `route(q, images, cfg)` receives the stored assets
precisely so this cross-check is possible; they are unused.

Fixture a09 is an email whose body says "Photos attached showing the mould on
the ceiling" but has **no attachments** (a common real-world mistake, and a
realistic hallucination trigger for a vision-LLM primed by the text). An
extraction asserting one mould-visible bathroom photo routes **AUTO_PUSH**
through the current gate despite zero images existing in the store. Confirmed
by the failing tests
`test_adversarial_fixture_routing[f89f5af50466a448]` and
`test_adversarial_all_review[eml8]`.

Fix: C3 must require that at least one `photo_assessment` entry with
`mould_visible=True` corresponds to an actually-stored image (match
`image_hash` against `images`, or at minimum require `images` to be non-empty
and `len(photo_assessment) <= len(images)`).

## Finding 3 — MAJOR: C4 trusts the LLM's `escalation_signals` entirely; a subfloor job auto-pushes when the model omits the flag

**File:** `quote_intake/router.py:99-105`
**Spec violated:** §8 C4, §4.1, §11 (golden fixture 11 establishes that a
subfloor mention must route REVIEW), SC-6.
**Demonstrated by:** `tests/fixtures/adversarial/a10_subfloor_single_room.eml`
(reviewer fixture).

C4 passes iff `q.escalation_signals == []` — a list only the LLM populates.
Some escalations are deterministically derivable from fields the router already
sees, and the rubric should not depend on the model remembering to flag them.
Fixture a10: the requester frames the subfloor itself as the single affected
"area" ("mould on the timbers in the subfloor... just that one area"), the
extraction claims `rooms_claimed=[subfloor]`, `room_count_stated=1`, matching
subfloor photo, and an empty `escalation_signals` list. Current gate:
**AUTO_PUSH**. A subfloor/cavity job is inherently an escalation per the spec's
own signal enum and golden fixture 11.

Fix: derive at minimum `subfloor_or_cavity` from
`RoomType.SUBFLOOR ∈ rooms_claimed` (or any photo `room_type_guess`) in the
router, independent of the model's signal list. (Note C6 already does this
correctly for the commercial case by keying off `requester_type`.)

## Finding 4 — MAJOR: reprocessing does not delete the email's prior output folder (delete-before-write only covers images)

**File:** `quote_intake/pipeline.py:129-157` (`_write_outputs` only mkdirs and
overwrites), `quote_intake/image_store.py:121-126` (`reset` covers
`images/<email_id>/` only)
**Spec violated:** §6.3 ("reprocessing the same .eml must first delete
`images/<email_id>/` **and the email's prior output folder** entirely"),
reviewer checklist #4 (the DocIngest orphaned-artifact hazard).

`ImageStore.reset()` correctly deletes `images/<email_id>/` before rewriting
(and the idempotency tests verify it), but nothing ever deletes
`out/<ROUTE>/<email_id>/`. Two confirmed consequences:

1. **Stale files inside the folder.** Empirically confirmed: process an email
   successfully (writes `extraction.json`), then reprocess it with a failing
   extractor — the run routes REVIEW with `pipeline_error:extract`, but the
   **stale `extraction.json` from the previous run remains** in the folder next
   to the preserved raw email. A human reviewer opening the folder sees an
   extraction that does not correspond to this decision.
2. **Orphaned folders on route flips.** With `shadow_mode: false`, an email
   whose route changes between runs (or whose config changed) leaves its full
   prior output folder behind under the other route directory — the same email
   then exists in both `AUTO_PUSH/` and `REVIEW/`.

The SC-7 tests (`test_idempotency_*`) only compare the images tree and
byte-identical re-runs of an unchanged input; they never exercise a changed
outcome, so this gap is untested.

## Finding 5 — MAJOR: evidence-grounding verification is bypassable and checks the wrong source material

**File:** `quote_intake/eval_harness.py:71-104` (`_verify_evidence`), `:168`
**Spec violated:** SC-3 ("every non-absent field's evidence snippet must appear
in the source material — the eval harness verifies this mechanically"),
reviewer checklist #5.

Three defects:

1. **Empty evidence passes** (`eval_harness.py:83-84`: `if not ev: return`). A
   hallucinated non-absent field with `evidence: ""` sails through the exact
   check the spec says must catch it. The bypass should be a violation:
   non-absent ⇒ non-empty evidence that grounds.
2. **Grounding is checked against the fixture's recorded `body_text`**
   (`exp.get("body_text", "")`, line 168), not the actual parsed source
   material of the email being evaluated. For the future private fixture sets
   (§15.4) with no recorded `body_text`, every check degrades to comparing
   against the empty string — where every snippet fails, or with the empty-
   evidence bypass, silently passes.
3. **PDF text is not searchable.** Fields legitimately sourced from `pdf_text`
   are checked against the email body only, so grounded PDF evidence is
   reported as a violation (and there is no path that loads the PDF text layer
   for grounding at all).

Also note `photo`-sourced evidence is accepted by keyword sniffing
("photo"/"image"/"page"... appearing anywhere in the string), which accepts
`"as shown in the photo"` as grounding for any value.

## Finding 6 — MAJOR: `quote-intake` CLI entry point is non-functional; suite only passes via `python -m pytest`

**File:** `pyproject.toml` (no `[build-system]` table)
**Spec violated:** §10 (the `quote-intake run` / `quote-intake eval` CLI is a
deliverable), SC-1 as written.

Without a `[build-system]`, uv treats the project as a virtual (non-package)
project: `quote_intake` is never installed into the environment and the
`[project.scripts]` entry point is never created. Confirmed:

- `uv run quote-intake ...` → `Failed to spawn: quote-intake: program not found`
- `uv run pytest` → 13 collection errors, `ModuleNotFoundError: No module
  named 'quote_intake'`

The suite passes only via `uv run python -m pytest` (which puts the cwd on
`sys.path`). The documented CLI (`quote-intake run <in> <out>`) cannot be
executed as specified. Fix: add a build-system (e.g. hatchling) so the package
installs and the script is generated.

## Finding 7 — MAJOR (live path; UNVERIFIED live pending API key): the real extractor cannot deliver images correctly to the model

**File:** `quote_intake/anthropic_extractor.py:107-128, 171-194`;
`quote_intake/prompts/extract_system.md` ("Photo assessment" section)
**Spec impact:** SC-3, SC-5, SC-6 — all three depend on this path.

Two code-level defects, verifiable without an API call:

1. **Image paths are resolved against the process CWD, not the image store.**
   `_image_block_from_asset` reads `Path(asset.stored_path)` —
   `"images/<email_id>/<file>"` relative to the *output directory* — with only
   a `cwd/images/...` fallback. The eval harness writes pipeline artefacts to
   a `tempfile.TemporaryDirectory()` (`eval_harness.py:134-136`), so in a live
   eval run **no stored image path resolves**; every image raises
   `FileNotFoundError`, is caught, and is silently skipped
   (`_build_messages`, log level INFO). The live model would see body text
   only. Extraction degrades to text-only silently — no photos means C3 should
   then fail on honest output, but SC-3/SC-5 are unmeasurable and the eval
   report would not say why. (The `base_dir` variant `_image_block` that could
   fix this is dead code — nothing calls it.)
2. **The prompt demands hashes the model is never given.** The prompt requires
   `photo_assessment.image_hash` to be "the hash provided in the image block's
   identifier", but `_build_messages` appends bare base64 image blocks with no
   interleaved identifier text. The model cannot emit correct hashes, so live
   `photo_assessment` entries can never be tied back to stored assets — which
   is also the cross-check Finding 2 needs. Interleave a text block
   (`"Image <hash> (<role>, <source_file>):"`) before each image.

Relatedly, the system prompt never embeds the actual QuoteRequest JSON schema —
it names some fields and says "conforming exactly to the QuoteRequest schema"
without showing the structure. Expect avoidable validation retries and
`extraction_invalid` failures live.

## Finding 8 — MINOR: extract-failure reason codes are inconsistent, and `extraction_invalid` is never emitted

**File:** `quote_intake/pipeline.py:278-297`; `quote_intake/anthropic_extractor.py:166-168`
**Spec violated:** §6.4 ("second failure → REVIEW with reason
`extraction_invalid`"), §6.7 (decision.json and decisions.jsonl should agree).

On extractor failure, the `RoutingDecision` (written to `decision.json`) gets
`"pipeline_error:extract:<exception text>"` while the `DecisionRecord` (written
to `decisions.jsonl`) gets `"pipeline_error:extract"` — the two artefacts for
the same decision disagree. And the spec's `extraction_invalid` reason code is
never produced: the pipeline collapses `ExtractionInvalidError` into the
generic `pipeline_error:extract`. Routing is still REVIEW in all cases (safe
direction), but the machine-readable reason taxonomy diverges from the spec.

## Finding 9 — MINOR: `make_extractor` unknown-provider fallback constructs a broken FakeExtractor

**File:** `quote_intake/extractor.py:128`

```python
return FakeExtractor({} if fixtures_dirs is None else FakeExtractor.combined(*fixtures_dirs))
```

When the provider is unrecognized and `fixtures_dirs` is provided, a
`FakeExtractor` *instance* is passed as the `fixtures_map`. The first
`email_id in self._map` then raises `TypeError` at extract time. The pipeline
contains it (`pipeline_error:extract` → REVIEW, safe direction), but the
intended behaviour per the builder's own `# DECISION` comment — a working fake
that routes via the rubric — does not happen. Should be
`FakeExtractor.combined(*fixtures_dirs)`.

## Finding 10 — MINOR: no range validation on `model_confidence_single_room` (or room counts)

**File:** `quote_intake/models.py:192-197`
**Spec violated:** §6.4 ("float 0–1").

`model_confidence_single_room: float = 0.0` is unconstrained; a live model
returning `1.5` (or a negative count in `room_count_*`) validates successfully.
`NaN` happens to fail C8 safely (`NaN >= floor` is False), and values > 1 only
ever pass a check they arguably should pass anyway — so this is not itself a
gate hole — but SC-3's premise is a schema-validated extraction. Add
`Field(ge=0.0, le=1.0)` (and `ge=0` on counts).

## Finding 11 — MINOR: fixture-count tests use `==`, structurally resisting the spec-mandated reviewer fixtures

**File:** `tests/test_fixtures_routing.py:66-71`
**Spec violated:** §11 ("**Minimum** 12 golden + 8 adversarial"), §14 reviewer
checklist #7 (reviewer must *add* adversarial fixtures).

`test_adversarial_fixture_count` asserts `len == 8` and the golden test
`len == 12`. The spec's own review protocol requires the reviewer to add at
least two adversarial fixtures, which this assertion turns into a guaranteed
test failure. Should be `>=`. (This accounts for 1 of the 8 failures after the
reviewer fixtures were added; the other 7 are the genuine Finding 2/3 safety
demonstrations.)

## Finding 12 — MINOR: eval harness SC-6 scope misses multi-room-by-photos golden fixtures

**File:** `quote_intake/eval_harness.py:154-158`

The SC-6 check classifies a golden fixture as "multi-room" only when the
*expected stated* count ≠ 1. Fixture g07 (text says one room, photos show two —
`room_count_assessed=2`) is a multi-room fixture in substance but is excluded
from the SC-6 violation scope; a live AUTO_PUSH on g07 would not be counted as
an SC-6 violation. Classify on `room_count_assessed` (or
`expected_route=REVIEW` with room-count reasons) as well.

---

## Reviewer checklist walkthrough (§14)

| # | Item | Result |
|---|------|--------|
| 1 | Trace every exception path in `pipeline.py`; no path where an error yields AUTO_PUSH or a missing log line | **PASS with caveat** — all parse/pdf/extract/route/template exception paths route REVIEW and log (verified in code + `tests/unit/test_pipeline.py`; templater failure on AUTO_PUSH correctly downgrades). Caveat: the page-cap path (Finding 1) is not an exception but is an unsafe non-error path; and a filesystem failure inside `_write_outputs`/`_append_decision_log` itself would propagate to the caller (contained by the CLI, but with no decision-log line). |
| 2 | `router.route` pure; C8 cannot pass the gate when any of C1–C7 fails | **PASS** — no I/O/clock/LLM in `router.py`; AUTO_PUSH requires all of C1–C8 (`router.py:188-189`); `test_floor_is_extra_brake` covers it. (But purity is achieved by ignoring `images` entirely — Finding 2.) |
| 3 | FakeExtractor in all CI tests; suite green with `ANTHROPIC_API_KEY` removed | **PASS** — 229/229 with the key removed (`env -u ANTHROPIC_API_KEY uv run python -m pytest`); anthropic tests use injected fake clients; the real client is constructed lazily. Note the suite must be invoked via `python -m pytest` (Finding 6). |
| 4 | Delete-before-write in `image_store`; no orphans | **FAIL** — images tree: yes (`reset()` + tests). Output folder: not deleted, stale/orphaned artefacts confirmed (Finding 4). |
| 5 | Evidence-grounding mechanically verified | **FAIL** — empty evidence bypasses the check; grounding compares against fixture-recorded body text only, never actual/PDF source (Finding 5). |
| 6 | Prompt: no hallucination-inducing instructions; "absent over guess" explicit | **PASS with caveat** — "absent over guess" and "never invent contact details" are explicit and well-worded; but the prompt demands per-image hashes the extractor never supplies (Finding 7.2) and omits the concrete JSON schema. |
| 7 | Judge adversarial fixtures; add ≥2 stricter ones; confirm SC-6 still holds | **FAIL** — the builder's 8 fixtures are reasonable but all defeat the gate via LLM-asserted fields (counts/signals/confidence). Both reviewer fixtures targeting *asserted-vs-derived* evidence (a09 hallucinated photos, a10 subfloor-as-single-room) route **AUTO_PUSH**. SC-6's offline analogue fails: the builder's own `test_sc6_passes_with_fake` and `test_adversarial_zero_auto_push` now fail with these fixtures in place. |
| 8 | Shadow mode defaults true; flipping requires config change, not CLI flag | **PASS** — `config.yaml` and `RoutingSettings` default `true`; no CLI flag touches it; placement forced to `REVIEW/` when on (SC-9 tested in `test_shadow_mode_all_in_review_folder`). |

## Success-criteria status (offline evidence only)

- **SC-1** PASS (via `python -m pytest` pipeline tests; but the `quote-intake` command itself cannot run — Finding 6).
- **SC-2** PASS (per-fixture expected image counts verified, incl. HEIC, PDF-embedded, rendered pages).
- **SC-3** UNVERIFIED — pending API key. Harness defects (Finding 5) must be fixed for the measurement to mean anything.
- **SC-4** PASS on the builder's 20 fixtures; **FAIL** on the reviewer's 22 (a09/a10 route AUTO_PUSH — Findings 2, 3).
- **SC-5** UNVERIFIED — pending API key.
- **SC-6** UNVERIFIED live — pending API key; its offline analogue **FAILS** on the reviewer adversarial fixtures. Additionally the live path cannot currently supply images to the model at all (Finding 7), which would invalidate any SC-6 run.
- **SC-7** PASS for the images tree; **FAIL** for output folders (Finding 4).
- **SC-8** PASS — 229/229 offline, no key, no network.
- **SC-9** PASS (tested).
- **SC-10** Partially verifiable offline: report structure exists (route table, field accuracy, confusion matrix, SC-6 section); UNVERIFIED live.

## Files added by this review

- `tests/fixtures/adversarial/a09_hallucinated_photos.eml` + `expected/f89f5af50466a448.json`
- `tests/fixtures/adversarial/a10_subfloor_single_room.eml` + `expected/5f498a664bd560e3.json`

These are intentionally left failing (8 suite failures, all mapping to
Findings 2, 3, and 11) as executable regression tests for the gate holes. No
builder code was modified.
