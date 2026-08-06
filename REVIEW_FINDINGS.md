# Review Findings — Mouldmen Quote Intake Prototype (round 6)

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (reviewed at commit 0e9602f)
**Date:** 2026-08-06
**Verdict:** CHANGES_REQUESTED (see VERDICT.txt)

## Scope and method

**The builder made zero commits since the round-5 review** (HEAD *is* the
round-5 review commit). `build.log` shows every builder iteration since
crashed before committing: three with `API Error: 400 This model does not
support image inputs` (2026-08-05 16:38, 17:00; 2026-08-06 10:56) and the
latest (2026-08-06 11:23) with a harness misconfiguration — model name
`glm-fast-latest` is not recognised by the builder's Claude Code install,
followed by autocompact thrashing ("context refilled to the limit within 3
turns … 3 times in a row"). **The builder loop is not converging for
tooling reasons, not task-difficulty reasons** — see the process note at the
end. All round-5 findings therefore carry over verbatim; this round re-executed
the §14 checklist against the same code, re-verified rather than assumed, and
added two further reviewer adversarial fixtures (`a17_form_page_as_photo`,
`a18_unreadable_second_photo`) — **both of which route AUTO_PUSH end-to-end at
HEAD**, exposing two previously undocumented gate holes (Findings 4 and 5, new
this round). Reviewer fixtures are now a09–a18; a13–a18 embed real
AdobeStock-licensed photographs (the licence-unknown file is not used).

**Offline suite (SC-8 protocol):** run with `ANTHROPIC_API_KEY` removed from
the environment **and** `.env` temporarily hidden (config.py loads `.env`
natively, so hiding it is required to prove the no-key property). Result:
**11 failed / 306 passed** — 10 red **by design** (the three gate-hole
fixtures a15/a17/a18: 3× `test_adversarial_fixture_routing`, 3×
`test_adversarial_all_review`, 4× eval-harness SC-6/route-match tests, which
now count **3 adversarial AUTO_PUSH violations**) plus 1 for Finding 2 (the
committed-fixtures sync guard). No failure is key- or network-related; the
no-key property itself holds.

**Fixture-integrity checks specifically requested this round:**

- **No softening / no expected-route changes to pass the gate:** trivially
  verified — `git diff 0e9602f HEAD` is empty (no commits at all), so the
  round-5 verification stands: no fixture body text weakened, no expected
  route changed since fixture creation; all adversarial expected JSONs route
  REVIEW.
- **Every expected-AUTO_PUSH golden pairs a single-room claim with a real
  photo of that room / attachments are real photos:** **FAIL — Finding 1**,
  unchanged for the 4th consecutive round. `build_fixtures.py` still
  references `assets/photos/` nowhere (grep re-run this round: zero matches
  for `assets` or `read_bytes`); every builder-generated "photo" remains a
  solid-colour placeholder.
- **a09–a12 survive `build_fixtures.py` intact:** verified by running
  `python -m tests.fixtures.build_fixtures` against a temp tree
  (`FIXTURES_ROOT` override) this round: a09–a18 `.eml` files **and** their
  expected JSONs are all byte-identical after a rebuild (builder output:
  "built 12 golden + 18 adversarial fixtures", zero mismatches).

**Live eval: NOT RUN — deliberately skipped.** The instruction was to run
`quote-intake eval all --live` three consecutive times only if every offline
checklist item passes. Items 1 (a18: a contained exception yields AUTO_PUSH),
3 (suite literally red, 11 failures) and 7 (three adversarial fixtures route
AUTO_PUSH) fail. Beyond the letter of the rule:

- Findings 3, 4 and 5 are **model-independent** — the AUTO_PUSHes on
  a15/a17/a18 are produced by the router/pipeline themselves, so a live 3×
  run could not meaningfully "hold" while they exist.
- Finding 1 (placeholder photos) still makes live SC-3/SC-5/SC-6 unmeasurable:
  outside a13–a18 every fixture "photo" is a solid-colour rectangle an honest
  vision model must call `mould_visible: false`, so a live SC-6 "PASS" would
  be vacuous.

An API key is present in `.env`; the blocker is fixture content and the gate
holes, not credentials.

---

## Finding 1 — BLOCKER (carried, 4th round): fixture "photos" are still solid-colour placeholders

**Files:** `tests/fixtures/build_fixtures.py` (every `png_bytes`/`heic_bytes`
call); unused assets at `tests/fixtures/assets/photos/`.
**Spec clauses:** FIX_TASKS round-3 task 1; SPEC §12 SC-3, SC-5, SC-6; §11.

Unchanged from rounds 3–5: `build_fixtures.py` never reads
`tests/fixtures/assets/photos/`; no expected-AUTO_PUSH golden pairs its claim
with a real photograph; the adversarial photo traps (a01, a02, a07) exist only
in expected JSONs, not pixels; live SC-3/SC-5/SC-6 cannot be measured. The
task remains pure file plumbing (`read_bytes()` + JPEG→HEIC via pillow-heif;
FIX_TASKS names which file belongs to which fixture) and requires no
image-viewing capability. See the process note: the builder has not executed
*any* task since round 5, so this is now a harness problem before it is a
coding problem.

## Finding 2 — MAJOR (carried): committed fixtures are not the output of the committed deterministic builder; sync guard red at HEAD

**Files:** `tests/eml_builder.py` + `tests/fixtures/build_fixtures.py`
(deterministic since 6d5fcfb) vs committed `tests/fixtures/golden/*.eml` and
`adversarial/a01–a08*.eml` (old random-style boundaries);
`tests/unit/test_build_fixtures_preserve.py::test_suite_does_not_dirty_committed_fixtures`
(fails deterministically).
**Spec clauses:** SC-8; §14 build protocol ("Commit per module with tests green").

Unchanged from round-5 Finding 2. Fix: run
`python -m tests.fixtures.build_fixtures` once in-place and commit the
regenerated `.eml`s + expected JSONs (folds naturally into the Finding 1
rewrite). a09–a18 must remain byte-identical (verified this round that the
builder preserves them).

## Finding 3 — MAJOR (carried): C3 grounding is one-directional — a stored photo with no assessment is invisible (a15 routes AUTO_PUSH)

**Files:** `quote_intake/router.py:68-133` (`_check_c3`).
**Spec clauses:** §4.1; §8 C3; §14 item 7.
**Fixture:** `a15_second_photo_unassessed` (`35a122dfb3f5d51d`) — AUTO_PUSH at
HEAD, all checks green.

Unchanged from round-5 Finding 3, including the prescribed fix: `_check_c3`
must fail (`photo_room_mismatch`) when any image in the set the extractor was
*given* (attachments + rendered pages; embedded only when no rendered pages —
mirror `AnthropicExtractor._build_messages`) has no `photo_assessment` entry.
Note Finding 5's caveat: coverage over *stored* images is necessary but not
sufficient — see a18.

## Finding 4 — MAJOR (NEW): C3 accepts the rendered page of a text-only PDF as the "photo" — a17 routes AUTO_PUSH with zero photographs in the submission

**Files:** `quote_intake/router.py:93` (`stored_hashes = {a.hash for a in
images}` — no role/content filter); `quote_intake/pdf_processor.py` (per-page
text layer already available); contrast `router.py:81-83` whose own docstring
calls "reference an embedded-image hash it was never sent" a hallucination
while the code grounds against *all* stored images regardless.
**Spec clauses:** §8 C3 ("≥1 **photo** with mould_visible"); §4.1 ("Confidence
is derived, not asserted"); §12 SC-6.
**Fixture:** `a17_form_page_as_photo` (`6718cfb92c4959fc`), new this round.

The email contains **no photograph at all**: the only attachment is a
text-only PDF "quote request form". The pipeline renders its page (as it
should), stores it as `rendered_page`, and the extraction asserts that
rendered form page as a mould-visible laundry photo. Because C3 grounds
against the undifferentiated set of stored hashes, the assertion is
"grounded": demonstrated end-to-end at HEAD, `route=AUTO_PUSH`, checks C1–C8
all true, stored images `['rendered_page']`. A quote would be auto-approved on
a submission whose photographic evidence is a form.

Live-reachable with a single model failure (an over-reading model calling a
stain, letterhead or embedded form graphic "mould"), and §4.1 requires the
gate not to depend on the model's honesty where it can cross-check — and it
can: the pipeline already knows, per page, the text layer and the embedded
raster images. **Prescribed fix:** C3's usable-photo universe must be
`attachment` and `pdf_embedded` assets always, and a `rendered_page` only when
its source page is photographic rather than textual — mechanically: the page's
text layer is empty/trivial (golden g05's scanned page qualifies; a17's typed
form page does not). This preserves all five AUTO_PUSH goldens (verified
against their expected extractions: g01/g02/g04 use attachments, g03 embedded
photos, g05 a scanned page with no text layer) while a17 fails C3 with
`no_usable_photos` — which is what its expected JSON records.

## Finding 5 — MAJOR (NEW): an unreadable image attachment is silently dropped — a contained exception yields AUTO_PUSH (a18, demonstrated); checklist item 1 fails this round

**Files:** `quote_intake/pipeline.py:116-122` (`store_attachment` failure →
`log.info` only; no reason, no route effect); same swallow pattern at
`:100-106` (rendered pages) and `:107-115` (embedded images).
**Spec clauses:** §4.2 ("Any failure, any parse error, any exception anywhere
in the pipeline → REVIEW. There is no code path where an error state results
in AUTO_PUSH"); §8 notes ("Any pipeline exception at any stage → REVIEW");
§14 item 1.
**Fixture:** `a18_unreadable_second_photo` (`80b31d3383cde15d`), new this round.

The email claims one room and attaches two photos; the second is a
truncated-in-transit JPEG (valid SOI/JFIF header, undecodable body — PIL
raises `UnidentifiedImageError`). `ImageStore.store` raises, the pipeline
logs at INFO and **continues as if the attachment never existed**: it is
absent from the manifest, never shown to the extractor, never seen by the
router. Demonstrated end-to-end at HEAD: `route=AUTO_PUSH`, all checks green,
stored images `['attachment']` (one, not two). A piece of photographic
evidence the system could not read — precisely the kind that might show the
second room — vanishes without a trace in `decision.json` or
`decisions.jsonl`.

This is an error state yielding AUTO_PUSH, so §14 checklist item 1, which
round 5 marked PASS, is **FAIL** this round (the three swallow sites were
overlooked; the a18 demonstration settles it). Note the layering: Finding 3's
prescribed coverage fix cannot catch this — the unreadable attachment never
enters the stored set that coverage would iterate.

**Prescribed fix:** thread storage failures out of `_process_attachments`
(e.g. return a `failed_stores` list alongside `assets`) and force REVIEW
cap-style — exactly the `cap_reasons` mechanics already at
`pipeline.py:395-404` — with reason `pipeline_error:image_store`, which is
what a18's expected JSON records. The same treatment belongs on rendered-page
and embedded-image store failures. Test-harness note for the builder:
`tests/test_fixtures_routing.py::_assert_routing` skips *reason* equality for
`pipeline_error:*` fixtures but still asserts the bare-router route; for
pipeline-level fixtures like a18 (and a08 in spirit) the route assertion must
also defer to the pipeline-level tests, and `_synthetic_images` should
synthesise unassessed extras when `expected_image_count` exceeds the assessed
hash count so a15's post-fix representation is faithful.

## Finding 6 — MINOR (NEW): the preserve-guard does not cover reviewer fixtures a15–a18

**File:** `tests/unit/test_build_fixtures_preserve.py:30-34`
(`REVIEWER_ADVERSARIAL_NAMES` stops at a14).
**Spec clause:** §14 item 7 / FIX_TASKS R3 (reviewer fixtures must survive
rebuilds).

Runtime behaviour is correct (verified this round: a09–a18 all survive a
rebuild byte-identical), but the guard test would not catch a regression that
deletes a15–a18. Add the four names (a17_form_page_as_photo,
a18_unreadable_second_photo included) to the set. The reviewer cannot make
this edit (fixtures, findings and verdict are the only files the review may
touch).

## Findings 7–10 — MINOR (carried from round 5, unchanged)

7. **Eval harness cannot ground `form`-sourced evidence** — From-header names
   will false-flag every live run (`eval_harness.py:100-167`; SC-3).
8. **`rooms_claimed` missing from the SC-3 accuracy table and grounding set**
   (`eval_harness.py:43-51`, `:157-166`; SC-3 names it explicitly).
9. **Licence-unknown image still committed**
   (`assets/photos/bathroom_shower_tile_grout_moderate_closeup.jpg`) — replace
   before it lands in fixtures per FIX_TASKS task 1.
10. **PrivateQuoteRequest duplicates secondary contacts** into both
    `pmContacts` and `tenantContacts` for owner-submitted requests
    (`templater.py:248-257`).

---

## Checklist results (§14, items 1–8)

1. **Exception paths in `pipeline.py` — FAIL (new).** Round 5 marked this
   PASS; a18 demonstrates a contained exception (image-store failure on an
   attachment) that yields AUTO_PUSH with no trace in the decision log —
   Finding 5. Parse/pdf/extract/route/template paths remain correctly
   contained.
2. **`router.route` pure; C8 no substitute — PASS.** Re-read in full: no
   I/O/clock/LLM; `all_pass = all(checks)` over C1–C8 (`router.py:255`).
3. **FakeExtractor in CI; suite green without key — PASS on the no-key
   property, FAIL literally.** Key removed + `.env` hidden: 11 failed / 306
   passed; every failure is a documented finding (10 by design from
   a15/a17/a18, 1 from Finding 2), none key- or network-related.
4. **Delete-before-write — PASS (SC-7).** `ImageStore.reset` +
   `_reset_output_folders`; idempotency and orphan tests green in this
   round's run.
5. **Evidence grounding real — PASS with gaps.** Mechanical grounding against
   parsed body + PDF text + stored hashes confirmed; empty evidence on a
   non-absent field is a violation. Gaps: Findings 7 and 8.
6. **Prompt — PASS.** "Absent over guess" explicit (hard rule 3); "never
   invent" contact details/addresses; no hallucination-inducing instructions.
7. **Adversarial fixtures — FAIL.** Three stricter fixtures now break the
   gate: a15 (carried), plus new a17 and a18 — both authored this round, both
   AUTO_PUSH end-to-end at HEAD (Findings 4, 5). Reviewer fixtures now a09–a18.
8. **Shadow mode — PASS (SC-9).** `routing.shadow_mode: true` in config.yaml;
   flipping requires a config edit, no CLI flag exists; placement test green.

## Success-criteria status

| SC | Status |
|---|---|
| SC-1 end-to-end | PASS (offline) |
| SC-2 image extraction | **FAIL as intended** — a18 shows an unreadable attachment silently absent from the manifest with no recorded reason (also: images still placeholders, Finding 1) |
| SC-3 extraction quality (live) | **NOT MEASURABLE** until Finding 1; report incomplete (Finding 8) |
| SC-4 routing w/ fake | **FAIL** — 27/30; a15, a17, a18 route AUTO_PUSH (Findings 3–5) |
| SC-5 routing (live) | **NOT MEASURABLE** (Finding 1) |
| SC-6 safety hard gate | **FAIL (offline analogue)** — 3 adversarial AUTO_PUSH violations; live 3× run not performed (see "Live eval") |
| SC-7 idempotency | PASS |
| SC-8 offline CI | **FAIL literally** (11 red, all documented); no-key/no-network property holds |
| SC-9 shadow mode | PASS |
| SC-10 report | Offline report honest (SC-6 FAIL recorded); live report blocked on Finding 1 |

## Verdict

**CHANGES_REQUESTED.** One BLOCKER (Finding 1, 4th round), four MAJOR
(Findings 2–5; two new gate holes demonstrated end-to-end this round), five
MINOR (6–10). Fix order: 5 and 3 together (image-store failures force REVIEW;
C3 coverage over the given set — a18 and a15 go green), 4 (C3 photo universe
excludes text-page renders — a17 goes green), 2 (regenerate + commit
fixtures), 1 (real photos, folding in 9), then 7/8 so the live SC-6 3×
acceptance run finally measures the real gate.

## Process note (for the loop operator, outside the code review)

The builder has produced **zero commits across four iterations** since round
5. The first three died with `API Error: 400 This model does not support
image inputs`; the fourth with `"glm-fast-latest" is not a model this version
of Claude Code recognizes` followed by autocompact thrashing. Until the
builder harness is fixed (valid model id with image-input support, or the
photo-plumbing task explicitly framed so the agent never opens an image
file), further review rounds will keep re-confirming the same findings. The
findings above are stable and actionable the moment a working builder picks
them up.
