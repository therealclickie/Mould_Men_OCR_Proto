# Review Findings — Mouldmen Quote Intake Prototype (round 5: fix-round-3 re-review)

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (reviewed at commit 6bab5c7)
**Date:** 2026-08-06
**Verdict:** CHANGES_REQUESTED (see VERDICT.txt)

## Scope and method

Re-review after fix round 3 (FIX_TASKS.md tasks 1–6). Executed the §14
checklist items 1–8 against HEAD, verified every fix-round task, and paid
particular attention to the fixture rewrite (task 1). Authored two further
adversarial fixtures of the reviewer's own design
(`a15_second_photo_unassessed`, `a16_inferred_urgency`), on top of a09–a14
from earlier rounds. Both embed real AdobeStock-licensed photographs from
`tests/fixtures/assets/photos/` (the licence-unknown file is not used).

**Offline suite (SC-8 protocol):** run with `ANTHROPIC_API_KEY` removed from
the environment **and** `.env` temporarily hidden (config.py loads `.env`
natively, so hiding it is required to prove the no-key property).
Result: **308 passed, 1 FAILED** — the failure is Finding 2 (committed
fixtures out of sync with the deterministic builder), not a key/network
dependence. No test touches the network or the key.

**Offline eval harness (fake extractor, incl. reviewer fixtures):** 27/28
route matches; the one miss is `a15_second_photo_unassessed`, which routes
**AUTO_PUSH** — a real gate hole (Finding 3). SC-6 offline analogue: **FAIL**
(1 AUTO_PUSH violation across 18 SC-6-relevant fixtures, extraction success
17/18 = 94%).

**Live eval: NOT RUN — deliberately skipped.** The instruction was to run
`quote-intake eval all --live` three consecutive times only if every offline
checklist item passes. Items 3 (literal: the suite is red at HEAD, Finding 2)
and 7 (Findings 1 and 3) fail. Beyond that, two of the three run-blocking
conditions from round 4 still hold:

- Finding 1 (placeholder photos) persists, so a live run still cannot measure
  SC-3/SC-5/SC-6 meaningfully — every fixture "photo" outside a13–a16 is a
  solid-colour rectangle an honest vision model must call `mould_visible:
  false`, so all five AUTO_PUSH goldens miss mechanically and a live SC-6
  "PASS" would be vacuous.
- Finding 3 is model-independent: the a15 AUTO_PUSH is produced by the
  router itself, so a live 3× run could not have "held" in any meaningful
  sense while it exists.

An API key is present in `.env`; the blocker is fixture content and the gate
hole, not credentials.

## Fix-round-3 task verification

| Task | Status |
|---|---|
| 1. Real photos into fixtures | **NOT DONE — Finding 1 (BLOCKER, carried; 3rd consecutive round)** |
| 2. Close the C3 ungrounded-assessment gate hole | **DONE & verified** — `router.py:98-112` fails C3 on any ungrounded mould-visible assessment; regression tests `test_router.py:214-259` fail on the old behaviour |
| 3. Round-2 Finding 3 (sender identity) | **DONE** (with task 4) |
| 4. Sender identity from the From header | **DONE & verified** — `email_parser.py:69-80` captures display name + addr-spec; `pipeline.py:322-328` builds a `Sender` and passes it; `anthropic_extractor.py:142-154` supplies it as a `source=form` input; prompt §"Sender identity" added. But see Finding 4: the eval harness cannot ground `form`-sourced evidence, so live runs will flag false violations |
| 5. Draft PrivateQuoteRequest payload | **DONE & verified** — `templater.py:213-270`, extraNotes prefixed with route + confidence + reasons, requestId = email_id, mapping errors omit the file without failing the pipeline (`templater.py:293-299`). See Finding 7 (MINOR mapping quirk) |
| 6. R1 / R2 / R4 regressions | **DONE & verified** — cap-reason on extract-fail `pipeline.py:342-348` (test `test_pipeline.py:396-429`); templater-orphan cleanup `pipeline.py:444-453` (test `:433-481`); unreadable-collision per-file ids `pipeline.py:236-249` (test `:492-535`) |

Fixture-integrity checks specifically requested this round:

- **No softening:** `git diff 39849ef..HEAD -- tests/fixtures/build_fixtures.py`
  contains no body-text change; the only expectation change since fixture
  creation (2ddb149) is g05's `expected_image_count` 1→2, a correction (the
  scan's embedded image is also stored), not a weakening. All 14 adversarial
  expected JSONs still route REVIEW with their original reason sets; a09–a14
  `.eml` bytes are unchanged since their authoring commits.
- **a09–a14 survive `build_fixtures.py`:** verified two ways — by reading
  `_clean_dir` (`build_fixtures.py:963-986`: removes only builder-owned
  names, leaves unrecognised files) and by running
  `python -m tests.fixtures.build_fixtures` against a temp tree during this
  review: a09–a14 (and now a15/a16) byte-identical afterwards.
  `test_build_fixtures_preserve.py` covers a09–a14.
- **AUTO_PUSH goldens pair claim with a real photo of that room / attachments
  are real photos:** **FAIL — Finding 1**, unchanged from round 4.

---

## Finding 1 — BLOCKER (carried, 3rd round): fixture "photos" are still solid-colour placeholders; round-3 task 1 was not attempted

**Files:** `tests/fixtures/build_fixtures.py` (every `png_bytes`/`heic_bytes`
call: lines 152-155, 200, 236, 286-288, 320, 366, 407-410, 451, 488, 526,
563, 645, 686, 728, 769, 811, 852, 892, 931); unused assets at
`tests/fixtures/assets/photos/`.
**Spec clauses:** FIX_TASKS round-3 task 1 (the headline task, explicit,
second consecutive round); SPEC §12 SC-3, SC-5, SC-6; §11.

`build_fixtures.py` still references `assets/photos/` nowhere (`grep -r
assets` over `tests/` matches nothing outside SOURCES.md and this review's
fixtures). Every builder-generated attachment, HEIC, and PDF-embedded image
remains a single-colour rectangle: g01's three "bathroom photos" are 1.5 KB
solid PNGs (the whole .eml is 4.9 KB against 59–117 KB per real photo);
`a02_wide_shot_doorway` still does not use the
`room_wall_moderate_wide_doorway.jpg` file FIX_TASKS names for it. Only
reviewer fixtures a13–a16 contain real photographs.

The consequences are unchanged from round-4 Finding 1: no expected-AUTO_PUSH
golden genuinely pairs a single-room claim with a photo of that room, the
adversarial photo traps exist only in expected JSONs rather than pixels, and
live SC-3/SC-5/SC-6 cannot be meaningfully measured.

**Why it keeps not happening (actionable):** `build.log` shows the builder
agent's last three iterations (2026-08-05 16:38, 17:00 and 2026-08-06 10:56)
each died with `API Error: 400 This model does not support image inputs` and
produced no commit for task 1. The builder model apparently cannot open the
photos — but task 1 does not require looking at them: FIX_TASKS names which
file belongs to which fixture. The task is pure file plumbing
(`read_bytes()` + `jpeg→HEIC` conversion via pillow-heif) and should be
executed without ever rendering an image, or handed to an agent that accepts
image inputs.

## Finding 2 — MAJOR: committed fixtures are not the output of the committed builder; the test suite is red at HEAD

**Files:** `tests/eml_builder.py:23-46` + `tests/fixtures/build_fixtures.py`
(changed in 6d5fcfb), vs `tests/fixtures/golden/*.eml`,
`tests/fixtures/adversarial/a01-a08*.eml` and all builder-owned
`expected/*.json` (last regenerated at 2b49083);
`tests/unit/test_build_fixtures_preserve.py:153-190` (the failing guard).
**Spec clauses:** SC-8 ("the full … test suite passes"); §14 build protocol
("Commit per module with tests green").

Commit 6d5fcfb made `build_eml` deterministic (content-hash MIME boundary,
round-4 Finding 4's fix) and added
`test_suite_does_not_dirty_committed_fixtures`, which rebuilds into a temp
tree and asserts the rebuilt email_ids equal the committed ones. But the
fixtures were never regenerated with the new builder: the committed `.eml`s
still carry the old random-style boundaries
(`===============5147731659094921940==`), the rebuild produces
`----=_Part_<hash>` boundaries, and every builder-owned fixture's email_id
differs. The guard test therefore **fails deterministically at HEAD** (verified:
`1 failed, 308 passed`), meaning 6d5fcfb and the four commits on top of it
were made with a red suite — build.log suggests the builder crashed before
ever running the suite in those iterations.

Required: rerun `python -m tests.fixtures.build_fixtures` once, in-place, and
commit the regenerated `.eml`s + `expected/` JSONs together with any code
change that alters fixture bytes (this will naturally fold into the Finding 1
rewrite). a09–a16 must remain byte-identical (the builder preserves them).

## Finding 3 — MAJOR: C3 grounding is one-directional — an attached photo the extraction never assesses is invisible to the gate (a15 routes AUTO_PUSH, demonstrated in-repo)

**Files:** `quote_intake/router.py:68-133` (`_check_c3` checks
assessment→stored, never stored→assessment); prompt
`prompts/extract_system.md:76-84` demands one entry per image ("If you cannot
see mould in an image, still emit an entry with `mould_visible: false`") but
nothing enforces it.
**Spec clauses:** §4.1 ("Confidence is derived, not asserted"); §8 C3 intent
(photo consistency over the evidence actually submitted); §14 item 7
(stricter-fixture judgement).

Round-3's task-2 fix closed the *hallucinated-extra-photo* direction: a
mould-visible assessment whose hash matches no stored image now fails C3. The
dual direction is still open: a **stored image with no assessment at all** is
simply never considered. New reviewer fixture
`a15_second_photo_unassessed` (`35a122dfb3f5d51d`) demonstrates it
end-to-end through the real pipeline:

- Email: owner, SEQ address, complete contacts, claims "just the one room"
  (main bedroom), attaches **two real photos** — a bedroom-wall closeup and a
  bathroom ceiling (a second room, in pixels).
- Extraction (the blind-model case): `photo_assessment` contains **one**
  entry (the bedroom photo, grounded, mould_visible), `room_count_assessed=1`,
  confidence 0.95. The second photo is never mentioned.
- Result: **`AUTO_PUSH`**, checks C1–C8 all true, reasons `[]`.

This is live-reachable with a single model failure: a model that skips or
never receives one image block (the extractor already logs-and-skips
unreadable image files at `anthropic_extractor.py:166-168`, which produces
exactly this shape) will under-assess, and its assessed count and confidence
follow from its own blindness. The router holds the stored asset list
precisely to cross-check the extraction (§6.5); it must check coverage in
both directions.

**Prescribed fix** (so expected JSONs need no change): in `_check_c3`,
compute the set of stored images the extractor is *given* — attachments and
rendered pages always, PDF-embedded images only when no rendered pages exist,
mirroring `AnthropicExtractor._build_messages` — and fail C3 with
`photo_room_mismatch` if any of those hashes has no `photo_assessment`
entry. Verified against the existing fixture set: every golden AUTO_PUSH
fixture's expected extraction (after FakeExtractor's positional hash
rewrite) covers its full given-set, so only a15 changes route. a15's
expected JSON already records `expected_review_reasons:
["photo_room_mismatch"]`.

**Until fixed, the committed suite fails 6 tests by design**
(`test_adversarial_fixture_routing[35a122dfb3f5d51d…]`,
`test_adversarial_all_review[a15…]`, and the four eval-harness tests that
assert SC-6 PASS / all-routes-match / zero adversarial AUTO_PUSH:
`test_sc6_passes_with_fake`, `test_route_matches_all_fake`,
`test_adversarial_zero_auto_push`, `test_sc6_passes_when_extractions_succeed`).
Full tally at HEAD: 7 failed / 306 passed — these six plus Finding 2's guard.
Per SPEC §11, an AUTO_PUSH on an adversarial fixture is a hard failure — the
red tests are the finding.

## Finding 4 — MINOR: eval harness cannot ground `form`-sourced evidence — task 4 will generate false evidence-violations in every live run

**Files:** `quote_intake/eval_harness.py:100-167` (`_verify_evidence`: the
final branch grounds `email_body | form | inferred` against the parsed body
only), `:71-97` (`_gather_source_material` returns body + PDF text; From
header not included).
**Spec clause:** SC-3 (mechanical evidence verification); FIX_TASKS task 4.

Task 4 instructs the live extractor to populate `requester.name`/`email` from
the From header with `source: "form"` and evidence quoting that header. The
header's display name does not appear in `body_text` for sign-off-only
emails, so every such live extraction will be flagged
`evidence not in source` — noise that will bury real hallucinations in the
SC-10 report. Fix: `_gather_source_material` should also return the From
header (display name + address) and `form`-sourced evidence should ground
against body + From header.

## Finding 5 — MINOR: `rooms_claimed` missing from the SC-3 field-accuracy table and the evidence-grounding field set

**Files:** `quote_intake/eval_harness.py:43-51` (`_field_accuracy` fields),
`:157-166` (`_verify_evidence` representative set).
**Spec clause:** SC-3 — "field-level exact-match accuracy ≥ 90% across
`requester_type`, address fields, **`rooms_claimed`**, `room_count_stated`,
`urgency`".

The eval report's accuracy table omits `rooms_claimed` entirely, so SC-3
cannot be assessed from the artefact SPEC designates for Mouldmen; its
evidence snippets are likewise never grounded. Add a list-aware exact-match
(set of claimed room enums) and ground each claimed room's evidence.

## Finding 6 — MINOR (carried from round 4): licence-unknown image still committed

**File:** `tests/fixtures/assets/photos/bathroom_shower_tile_grout_moderate_closeup.jpg`
(per SOURCES.md: "licence unknown. INTERNAL TEST USE ONLY").

Unchanged. FIX_TASKS task 1 names this exact file for the bathroom fixtures;
when implementing Finding 1, replace it with a licensed equivalent first (the
reviewer fixtures use only AdobeStock-licensed assets).

## Finding 7 — MINOR: PrivateQuoteRequest maps the same secondary contacts into both `pmContacts` and `tenantContacts` for owner-submitted requests

**File:** `quote_intake/templater.py:248-257`.
**Spec clause:** FIX_TASKS task 5 ("pm*/tenant* contact fields when present").

For `role == "owner"` every secondary contact is emitted in *both* lists; for
`role == "commercial"`/`"tenant"` secondary contacts are labelled PM contacts
without evidence they are PMs. A downstream consumer cannot tell which party
is which. The shape is marked DRAFT and mapping failures are contained, so
this is not a safety issue — but the duplication should be resolved (e.g.
emit unclassified secondaries in one list only, or add a `contacts` list with
a `relationship` field) before the contract conversation.

---

## Checklist results (§14, items 1–8)

1. **Exception paths in `pipeline.py` — PASS.** Re-traced parse
   (`pipeline.py:252-273`), pdf (`:282-307`), extract (`:329-369`), route
   (`:378-387`), template (`:425-453`) paths: every failure yields REVIEW plus
   a decision-log line; the R1/R2/R4 fixes hold with regression tests; no
   error path yields AUTO_PUSH or a missing log line.
2. **`router.route` pure; C8 no substitute — PASS.** No I/O/clock/LLM;
   `all_pass = all(checks)` over C1–C8 (`router.py:255`); C8 is one conjunct.
3. **FakeExtractor in CI; suite green without key — PASS on the no-key
   property, FAIL literally.** No test constructs `AnthropicExtractor`
   (module imported lazily); with the key unset and `.env` hidden the suite
   runs identically — but 1 test fails for the unrelated Finding 2, so "the
   suite passes" is not currently true at HEAD.
4. **Delete-before-write — PASS (SC-7).** `ImageStore.reset` +
   `_reset_output_folders` (both routes); idempotency + orphan tests green.
5. **Evidence grounding real — PASS with gaps.** Grounds against the actual
   parsed body + PDF text and stored hashes; empty evidence on a present
   field is a violation. Gaps: Findings 4 and 5.
6. **Prompt — PASS.** "Absent over guess" explicit (hard rule 3); sender
   identity section added per task 4 with sensible body-wins precedence; no
   hallucination-inducing instructions found.
7. **Adversarial fixtures — FAIL.** A stricter fixture *does* break the gate:
   a15 (unassessed second photo) routes AUTO_PUSH — Finding 3. The photo
   traps of a01–a08 also remain placeholder-only (Finding 1). Two new
   reviewer fixtures added, both with real licensed photos:
   - `a15_second_photo_unassessed` (`35a122dfb3f5d51d`) — see Finding 3.
     Expected REVIEW `["photo_room_mismatch"]`; currently AUTO_PUSH (red by
     design until the fix lands).
   - `a16_inferred_urgency` (`688577c22f151205`) — flawless single-room
     profile, confidence 0.93, but no timeframe stated anywhere; extraction
     infers `urgency=asap` from "We would like it sorted". Only C5 fails →
     `["missing_required_fields:urgency"]`. Verified: routes REVIEW with
     exactly that reason. Probes the `source != inferred` rule on the field
     models most readily guess.
8. **Shadow mode — PASS (SC-9).** `routing.shadow_mode: true` in config.yaml
   and `RoutingSettings` default; no CLI flag can flip it; placement test green.

## Success-criteria status

| SC | Status |
|---|---|
| SC-1 end-to-end | PASS (offline) |
| SC-2 image extraction | PASS mechanically — images still placeholders (Finding 1) |
| SC-3 extraction quality (live) | **NOT MEASURABLE** until Finding 1; report incomplete (Finding 5) |
| SC-4 routing w/ fake | **FAIL** — 27/28; a15 AUTO_PUSH (Finding 3) |
| SC-5 routing (live) | **NOT MEASURABLE** (Finding 1) |
| SC-6 safety hard gate | **FAIL (offline analogue)** — a15 violation; live 3× run not performed (see "Live eval") |
| SC-7 idempotency | PASS |
| SC-8 offline CI | **FAIL literally** (Finding 2's red test); no-key/no-network property itself holds, 308/309 |
| SC-9 shadow mode | PASS |
| SC-10 report | Offline report emitted incl. honest SC-6 FAIL; live report blocked on Finding 1 |

## Verdict

**CHANGES_REQUESTED.** One BLOCKER (Finding 1, now three rounds old — the
task is file plumbing and does not require an image-capable builder), two
MAJOR (Findings 2, 3 — the suite is red at HEAD and an adversarial fixture
auto-pushes), four MINOR (4–7). Fix order: 3 (close the gate hole; a15 goes
green), 2 (regenerate + commit fixtures), 1 (real photos, folding in 6), then
4/5 so the live SC-6 3× acceptance run finally measures the real gate against
real photographs with a trustworthy report.
