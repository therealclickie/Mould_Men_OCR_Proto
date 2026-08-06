# Review Findings — Mouldmen Quote Intake Prototype (round 7)

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (reviewed at commit 215996e)
**Date:** 2026-08-06
**Verdict:** CHANGES_REQUESTED (see VERDICT.txt)

## Scope and method

**The builder made zero commits since the round-6 review** — HEAD *is* the
round-6 review commit (215996e). `build.log` records three further builder
iterations since (2026-08-06 10:56, 11:23, 11:40), all crashed before doing
any work: one with `API Error: 400 This model does not support image inputs`
and two with the `"glm-fast-latest" is not a model this version of Claude
Code recognizes` harness misconfiguration followed by autocompact thrashing.
That is now **seven consecutive builder iterations with zero commits** across
rounds 5–7 — see the process note at the end. All round-6 findings therefore
carry over; this round re-executed the §14 checklist against the same code
(every carried item re-verified from the source, not assumed) and added two
further reviewer adversarial fixtures — **both of which route AUTO_PUSH
end-to-end at HEAD with an *honest* extractor**, exposing two previously
undocumented structural gate holes (Findings 11 and 12, new this round).
Reviewer fixtures are now a09–a20.

**Offline suite (SC-8 protocol):** run with `ANTHROPIC_API_KEY` removed from
the environment **and** `.env` temporarily hidden (config.py loads `.env`
natively, so hiding it is required to prove the no-key property). Result
before this round's fixtures: **11 failed / 306 passed** — identical to round
6. After adding a19/a20: **11 failed / 310 passed** (the same 11: 10 red by
design from the a15/a17/a18 gate holes, 1 from the Finding 2 sync guard; the
4 new a19/a20 tests are green — see below for why their holes do not surface
in FakeExtractor tests). No failure is key- or network-related; the no-key
property itself holds.

**New fixtures this round (SPEC §14 item 7):**

- `a19_inline_second_photo` (`0d05e260ca87eddf`) — the second photo is an
  **inline** MIME part (`Content-Disposition: inline` + `Content-ID`, the way
  phone mail clients commonly embed photos). It is a wide shot of a
  *different room*. The parser silently drops it (Finding 11).
- `a20_subject_only_second_room` (`313bf73a5e26f57e`) — the second affected
  area ("garage ceiling") and spreading language ("getting worse") appear
  **only in the Subject header**; the body claims a single room. The
  extractor is never shown the subject (Finding 12).

Both were demonstrated end-to-end at HEAD with an **honest-model stub** — an
extractor that faithfully reports exactly the evidence the pipeline gives it
(stored images + body text), with *no model error of any kind*:

```
a19_inline_second_photo:      route=AUTO_PUSH  checks C1–C8 all true  stored images: ['attachment']  (1 of 2)
a20_subject_only_second_room: route=AUTO_PUSH  checks C1–C8 all true  stored images: ['attachment']
```

This is a stronger demonstration than a17/a18 (which need one model
over-reading): for a19/a20 **no possible model can catch the second room,
because the pipeline never shows it the evidence.** Their expected JSONs
record the correct full-evidence extraction (route REVIEW), so the committed
FakeExtractor tests stay green at HEAD — the holes are live-only, which is
precisely what makes them dangerous ahead of the SC-6 live acceptance run.

**Fixture-integrity checks specifically requested this round:**

- **No softening / no expected-route changes to pass the gate:** `git diff
  215996e` contains only this round's four new fixture files (verified via
  `git status` — tree otherwise clean, zero builder commits), so the round-5/6
  verification stands: no fixture body text weakened, no expected route
  changed since fixture creation. All 20 adversarial expected JSONs route
  REVIEW (grep re-run this round: zero `AUTO_PUSH`).
- **Every expected-AUTO_PUSH golden pairs a single-room claim with a real
  photo of that room / attachments are real photos:** **FAIL — Finding 1**,
  unchanged for the 5th consecutive round. `build_fixtures.py` still
  references `assets/photos/` nowhere (grep re-run this round: zero matches
  for `assets` or `read_bytes`); every builder-generated "photo" in g01–g05
  remains a solid-colour placeholder from `png_bytes`/`jpeg_bytes`/
  `heic_bytes`.
- **a09–a12 survive `build_fixtures.py` intact:** verified by running
  `python -m tests.fixtures.build_fixtures` against a temp tree
  (`FIXTURES_ROOT` override) this round: reviewer fixtures a09–a20 (`.eml`
  **and** expected JSONs, the new a19/a20 included) are all byte-identical
  after a rebuild. The same diff re-demonstrates Finding 2: every
  builder-generated `.eml` (g01–g11, a01–a08) differs from its rebuilt form
  and the rebuilt expected JSONs land under different email_ids.

**Live eval: NOT RUN — deliberately skipped.** The instruction was to run
`quote-intake eval all --live` three consecutive times only if every offline
checklist item passes. Items 1 (a18: a contained exception yields AUTO_PUSH),
3 (suite literally red, 11 failures) and 7 (five reviewer fixtures now break
the gate: a15/a17/a18 in committed tests, a19/a20 by honest-model
demonstration) fail. Beyond the letter of the rule:

- Findings 3, 4, 5, 11 and 12 are **model-independent** — the AUTO_PUSHes are
  produced by the router/pipeline/parser themselves, so a live 3× run could
  not meaningfully "hold" while they exist; a19 and a20 would AUTO_PUSH live
  *by construction*.
- Finding 1 (placeholder photos) still makes live SC-3/SC-5/SC-6
  unmeasurable: outside the reviewer fixtures a13–a20, every fixture "photo"
  is a solid-colour rectangle an honest vision model must call
  `mould_visible: false`, so a live SC-6 "PASS" would be vacuous.

An `ANTHROPIC_API_KEY` **is** present in `.env` (verified this round); the
blocker is fixture content and the gate holes, not credentials.

---

## Finding 1 — BLOCKER (carried, 5th round): fixture "photos" are still solid-colour placeholders

**Files:** `tests/fixtures/build_fixtures.py` (every `png_bytes`/`jpeg_bytes`/
`heic_bytes` call); unused assets at `tests/fixtures/assets/photos/`.
**Spec clauses:** FIX_TASKS round-3 task 1; SPEC §12 SC-3, SC-5, SC-6; §11.

Unchanged from rounds 3–6: `build_fixtures.py` never reads
`tests/fixtures/assets/photos/`; no expected-AUTO_PUSH golden pairs its claim
with a real photograph; the adversarial photo traps (a01, a02, a07) exist only
in expected JSONs, not pixels; live SC-3/SC-5/SC-6 cannot be measured. The
task remains pure file plumbing (`read_bytes()` + JPEG→HEIC via pillow-heif;
FIX_TASKS names which file belongs to which fixture) and requires no
image-viewing capability.

## Finding 2 — MAJOR (carried): committed fixtures are not the output of the committed deterministic builder; sync guard red at HEAD

**Files:** `tests/eml_builder.py` + `tests/fixtures/build_fixtures.py`
(deterministic since 6d5fcfb) vs committed `tests/fixtures/golden/*.eml` and
`adversarial/a01–a08*.eml` (old random-style boundaries);
`tests/unit/test_build_fixtures_preserve.py::test_suite_does_not_dirty_committed_fixtures`
(fails deterministically).
**Spec clauses:** SC-8; §14 build protocol ("Commit per module with tests green").

Unchanged from rounds 5–6, re-demonstrated this round by the temp-tree
rebuild (every builder `.eml` differs; rebuilt expected JSONs land under new
email_ids). Fix: run `python -m tests.fixtures.build_fixtures` once in-place
and commit the regenerated `.eml`s + expected JSONs (folds naturally into the
Finding 1 rewrite). a09–a20 must remain byte-identical (verified this round
that the builder preserves all of them).

## Finding 3 — MAJOR (carried): C3 grounding is one-directional — a stored photo with no assessment is invisible (a15 routes AUTO_PUSH)

**Files:** `quote_intake/router.py:68-133` (`_check_c3`).
**Spec clauses:** §4.1; §8 C3; §14 item 7.
**Fixture:** `a15_second_photo_unassessed` (`35a122dfb3f5d51d`) — AUTO_PUSH at
HEAD, all checks green (red in committed tests by design).

Unchanged from rounds 5–6, including the prescribed fix: `_check_c3` must
fail (`photo_room_mismatch`) when any image in the set the extractor was
*given* (attachments + rendered pages; embedded only when no rendered pages —
mirror `AnthropicExtractor._build_messages`) has no `photo_assessment` entry.
Note the layering caveats: coverage over *stored* images cannot catch a18
(never stored, Finding 5) or a19 (never parsed, Finding 11).

## Finding 4 — MAJOR (carried): C3 accepts the rendered page of a text-only PDF as the "photo" (a17 routes AUTO_PUSH with zero photographs)

**Files:** `quote_intake/router.py:93` (`stored_hashes = {a.hash for a in
images}` — no role/content filter); `quote_intake/pdf_processor.py` (per-page
text layer already available).
**Spec clauses:** §8 C3 ("≥1 **photo** with mould_visible"); §4.1; §12 SC-6.
**Fixture:** `a17_form_page_as_photo` (`6718cfb92c4959fc`) — AUTO_PUSH
end-to-end at HEAD (red in committed tests by design).

Unchanged from round 6. Prescribed fix unchanged: C3's usable-photo universe
must be `attachment` and `pdf_embedded` assets always, and a `rendered_page`
only when its source page is photographic rather than textual (empty/trivial
text layer — golden g05's scanned page qualifies; a17's typed form page does
not). Preserves all five AUTO_PUSH goldens; a17 fails C3 with
`no_usable_photos`, which is what its expected JSON records.

## Finding 5 — MAJOR (carried): an unreadable image attachment is silently dropped — a contained exception yields AUTO_PUSH (a18)

**Files:** `quote_intake/pipeline.py:116-122` (`store_attachment` failure →
`log.info` only); same swallow pattern at `:100-106` (rendered pages) and
`:107-115` (embedded images).
**Spec clauses:** §4.2 ("There is no code path where an error state results
in AUTO_PUSH"); §8 notes; §14 item 1.
**Fixture:** `a18_unreadable_second_photo` (`80b31d3383cde15d`) — AUTO_PUSH
end-to-end at HEAD (red in committed tests by design).

Unchanged from round 6. Prescribed fix unchanged: thread storage failures out
of `_process_attachments` (e.g. a `failed_stores` list alongside `assets`)
and force REVIEW cap-style — the `cap_reasons` mechanics already at
`pipeline.py:395-404` — with reason `pipeline_error:image_store`, applied to
all three swallow sites. Test-harness notes from round 6 (pipeline-level
route assertions; `_synthetic_images` unassessed extras) still apply.

## Finding 11 — MAJOR (NEW): inline image parts are silently dropped by the parser — a second-room photo vanishes before storage (a19 routes AUTO_PUSH)

**Files:** `quote_intake/email_parser.py:124-130` (`_collect_attachments`:
`if disp != "attachment": continue` drops `Content-Disposition: inline`
parts and parts with no disposition; `:128-129` additionally drops
filename-less parts, so a pasted photo with only a Content-ID is also lost).
Note the drop is not even recorded — the `skipped` list only receives
*unsupported* types, so an inline photo leaves no trace in any log.
**Spec clauses:** §2 goal 2 ("Extract **every** image: standalone attachments
and images embedded inside PDFs"); §12 SC-2 ("100% of email-attached photos …
present in the image store"); §4.1/§4.3 (false auto-pushes structurally
impossible); §12 SC-6.
**Fixture:** `a19_inline_second_photo` (`0d05e260ca87eddf`), new this round.

The email claims one room (bathroom) and carries two real photographs: one as
a regular attachment (bathroom window closeup) and one as an **inline** part
with `Content-Disposition: inline` and a `Content-ID` — a wide shot of a
different room. Inline delivery is how iOS Mail, Outlook and Gmail commonly
transmit photos placed in the message body, so this is an everyday email
shape, not an exotic one. Verified at HEAD: `parse_eml` returns **one**
attachment; the inline photo is absent from the manifest, never shown to the
extractor, never seen by the router, and appears in no log. With an honest
extractor faithfully reporting the evidence it was given, the pipeline routes
**AUTO_PUSH, checks C1–C8 all true** — a quote would be auto-approved while a
photo of a second affected room sat unread inside the very email being
quoted. No model, however good, can catch it: the evidence is discarded
before extraction. Findings 3 and 5's prescribed fixes cannot catch this
either — the image never enters the parsed attachment set, let alone the
stored set.

**Prescribed fix:** `_collect_attachments` must collect every part whose
content type is `image/*` (or a supported extension) regardless of
disposition — `attachment`, `inline`, or none — synthesising a filename from
the Content-ID or a part index when absent, and must record any image part it
still cannot collect so the pipeline can force REVIEW (Finding 5's
`failed_stores` mechanics extend naturally). The body-text walker already
skips non-text parts, so collecting inline images cannot regress body
extraction. After the fix a19 stores 2 images and the correct extraction
(both photos assessed, two distinct rooms) routes REVIEW with
`room_count_ambiguous` + `photo_room_mismatch` + `low_model_confidence` —
which is what its expected JSON records; its committed tests are green at
HEAD and stay green after the fix.

## Finding 12 — MAJOR (NEW): the Subject header is never shown to the extractor nor included in the grounding corpus — a second room named only in the subject is structurally invisible (a20 routes AUTO_PUSH)

**Files:** `quote_intake/pipeline.py:328` (`extractor.extract(parsed.body_text,
assets, sender)` — subject parsed at `email_parser.py:184` but never passed);
`quote_intake/anthropic_extractor.py:141-155` (`_build_messages` sends From
header + body + images only); `quote_intake/eval_harness.py:71-97` +
`:100-154` (grounding corpus is body + PDF text only, so subject-sourced
evidence can never be grounded either).
**Spec clauses:** §12 SC-6 and §4.1/§4.3 (the gate must make false
auto-pushes structurally impossible; here the pipeline *withholds* evidence
from every layer that could use it). §6.4's protocol signature
(`extract(body_text, images)`) is arguably the root cause — flagged under
§14 item 7, which exists precisely to catch fixtures stricter than the spec
contemplated.
**Fixture:** `a20_subject_only_second_room` (`313bf73a5e26f57e`), new this
round.

The subject line — `Mould quote - bathroom + garage ceiling getting worse -
7 Kestrel Pl` — names a second affected area and contains spreading
language. The body claims a single room ("It's just the one room"), as
requesters habitually do when the subject already carries the summary.
Verified at HEAD: the `body_text` handed to the extractor contains no
occurrence of "garage"; with an honest extractor the pipeline routes
**AUTO_PUSH, checks C1–C8 all true**. As with a19, no model can catch this —
the evidence never reaches it. A subject line is often the *most* condensed
statement of scope in a real email; discarding it from a scope-deciding gate
is a live SC-6 hole requiring zero model error.

**Prescribed fix:** include the subject in the extraction input (e.g. a
labelled `Subject:` text block ahead of the body in
`_build_messages`, and prepend it to the body text given to `FakeExtractor`
protocol callers), and include the subject in the eval harness's grounding
corpus (`_gather_source_material` returning it alongside body text) so
subject-sourced fields ground rather than false-flag. Keep `source:
"email_body"` for subject-derived fields — the subject is part of the email a
requester wrote. After the fix, a correct extraction of a20 counts two
claimed areas and routes REVIEW with `room_count_not_one` +
`room_count_ambiguous` + `photo_room_mismatch` +
`escalation_multiple_areas_language` + `escalation_spreading_language` +
`low_model_confidence` — which is what its expected JSON records; its
committed tests are green at HEAD and stay green after the fix. Note a20
also concretely re-demonstrates Finding 8: even post-fix, the harness's
grounding set omits `rooms_claimed`, so the garage claim's evidence would
still never be checked.

## Finding 6 — MINOR (carried, extended): the preserve-guard does not cover reviewer fixtures a15–a20

**File:** `tests/unit/test_build_fixtures_preserve.py:30-34`
(`REVIEWER_ADVERSARIAL_NAMES` stops at a14).
**Spec clause:** §14 item 7 / FIX_TASKS R3 (reviewer fixtures must survive
rebuilds).

Runtime behaviour is correct (verified this round: a09–a20 all survive a
rebuild byte-identical), but the guard test would not catch a regression that
deletes a15–a20. Add the six names (through `a19_inline_second_photo` and
`a20_subject_only_second_room`). The reviewer cannot make this edit (fixtures,
findings and verdict are the only files the review may touch).

## Finding 13 — MINOR (NEW): SC-2 image-count assertion only covers the golden set — adversarial `expected_image_count` is never checked

**File:** `tests/test_pipeline_golden.py:73-81` (`test_image_counts`
parametrised over `GOLDEN.glob("*.eml")` only).
**Spec clause:** §12 SC-2 ("for **every** fixture, 100% of email-attached
photos … verified against per-fixture expected image counts").

Every adversarial expected JSON carries `expected_image_count`, but no test
reads it. This is exactly where a18 (stores 1 of 2) and a19 (parses 1 of 2)
would have been caught mechanically. Extend the parametrisation to the
adversarial set (a08's corrupt PDF and a18's expected counts already reflect
their pipeline behaviour post-fix).

## Findings 7–10 — MINOR (carried from rounds 5–6, unchanged)

7. **Eval harness cannot ground `form`-sourced evidence** — From-header names
   will false-flag every live run (`eval_harness.py:100-167`; SC-3).
8. **`rooms_claimed` missing from the SC-3 accuracy table and grounding set**
   (`eval_harness.py:43-51`, `:157-166`; SC-3 names it explicitly) — see
   Finding 12 for a concrete consequence.
9. **Licence-unknown image still committed**
   (`assets/photos/bathroom_shower_tile_grout_moderate_closeup.jpg`) — replace
   before it lands in fixtures per FIX_TASKS task 1. (Not used by any
   reviewer fixture, a19/a20 included.)
10. **PrivateQuoteRequest duplicates secondary contacts** into both
    `pmContacts` and `tenantContacts` for owner-submitted requests
    (`templater.py:248-257`).

---

## Checklist results (§14, items 1–8)

1. **Exception paths in `pipeline.py` — FAIL (carried).** a18 demonstrates a
   contained exception (image-store failure) yielding AUTO_PUSH with no trace
   in the decision log — Finding 5. a19 adds the parser-layer sibling: a
   MIME part the code *chooses* not to collect vanishes equally silently
   (Finding 11). Parse/pdf/extract/route/template paths remain correctly
   contained.
2. **`router.route` pure; C8 no substitute — PASS.** Re-read in full this
   round: no I/O/clock/LLM; `all_pass = all(checks)` over C1–C8
   (`router.py:255`); C8 cannot rescue a C1–C7 failure.
3. **FakeExtractor in CI; suite green without key — PASS on the no-key
   property, FAIL literally.** Key removed + `.env` hidden: 11 failed / 310
   passed; every failure is a documented finding (10 by design from
   a15/a17/a18, 1 from Finding 2), none key- or network-related.
4. **Delete-before-write — PASS (SC-7).** `ImageStore.reset` +
   `_reset_output_folders` re-read; idempotency and orphan tests green in
   this round's runs.
5. **Evidence grounding real — PASS with gaps.** Mechanical grounding against
   parsed body + PDF text + stored hashes confirmed; empty evidence on a
   non-absent field is a violation. Gaps: Findings 7, 8, and the subject
   exclusion (Finding 12).
6. **Prompt — PASS.** Re-read this round: "absent over guess" explicit (hard
   rule 3); "never invent" contact details/addresses; no
   hallucination-inducing instructions.
7. **Adversarial fixtures — FAIL.** Five reviewer fixtures now break the
   gate: a15/a17/a18 (AUTO_PUSH end-to-end in committed tests, red by
   design) plus new a19/a20 (AUTO_PUSH end-to-end under an honest extractor —
   the committed tests stay green because the FakeExtractor bypasses the
   discarded-evidence path; the holes are live-only and model-independent).
   Reviewer fixtures now a09–a20.
8. **Shadow mode — PASS (SC-9).** `routing.shadow_mode: true` in config.yaml;
   flipping requires a config edit, no CLI flag exists (re-grepped);
   placement test green.

## Success-criteria status

| SC | Status |
|---|---|
| SC-1 end-to-end | PASS (offline) |
| SC-2 image extraction | **FAIL** — a18 (unreadable attachment) and now a19 (inline part) each show an email photo absent from the manifest with no recorded reason; adversarial counts never asserted (Finding 13); golden photos still placeholders (Finding 1) |
| SC-3 extraction quality (live) | **NOT MEASURABLE** until Finding 1; report gaps (Findings 7, 8, 12) |
| SC-4 routing w/ fake | **FAIL** — 29/32; a15, a17, a18 route AUTO_PUSH (Findings 3–5) |
| SC-5 routing (live) | **NOT MEASURABLE** (Finding 1); a19/a20 would miss in the unsafe direction by construction |
| SC-6 safety hard gate | **FAIL (offline analogue)** — 3 adversarial AUTO_PUSH violations in committed tests, plus 2 honest-model AUTO_PUSH demonstrations (a19, a20); live 3× run not performed (see "Live eval") |
| SC-7 idempotency | PASS |
| SC-8 offline CI | **FAIL literally** (11 red, all documented); no-key/no-network property holds |
| SC-9 shadow mode | PASS |
| SC-10 report | Offline report honest (SC-6 FAIL recorded); live report blocked on Finding 1 |

## Verdict

**CHANGES_REQUESTED.** One BLOCKER (Finding 1, 5th round), six MAJOR
(Findings 2–5 carried; 11 and 12 new — two structural evidence-discard holes
demonstrated end-to-end with an honest extractor), five MINOR (6–10, 13).
Fix order: 11 and 5 together (collect inline/undisposed image parts; storage
and collection failures force REVIEW — a18/a19 close), 3 (C3 coverage over
the given set — a15 closes), 4 (C3 photo universe excludes text-page renders
— a17 closes), 12 (subject into extraction input + grounding corpus — a20
closes), 2 (regenerate + commit fixtures), 1 (real photos, folding in 9),
then 6/7/8/13 so the live SC-6 3× acceptance run finally measures the real
gate.

## Process note (for the loop operator, outside the code review)

The builder has produced **zero commits across seven iterations** since
round 5 (three more this round: 2026-08-06 10:56, 11:23, 11:40). The failure
modes are unchanged — `API Error: 400 This model does not support image
inputs`, and `"glm-fast-latest" is not a model this version of Claude Code
recognizes` followed by autocompact thrashing. Until the builder harness is
fixed (valid model id with image-input support, or the photo-plumbing task
explicitly framed so the agent never opens an image file), further review
rounds will keep re-confirming the same findings while the finding count
grows. The findings above are stable and actionable the moment a working
builder picks them up.
