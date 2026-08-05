# Review Findings — Mouldmen Quote Intake Prototype (round 4: fix-round-2 re-review)

**Reviewer:** Claude Fable 5 (per SPEC.md §14 reviewer checklist)
**Branch:** overnight-build (reviewed at commit 2b49083)
**Date:** 2026-08-05
**Verdict:** CHANGES_REQUESTED (see VERDICT.txt)

## Scope and method

Re-review after fix round 2 (FIX_TASKS.md, tasks 1–5). Executed the §14
Fable 5 checklist items 1–8 against HEAD, verified each fix-round task,
and paid particular attention to the fixture rewrite (task 1). Authored two
further adversarial fixtures of the reviewer's own design
(`a13_boundary_out_of_zone`, `a14_unstated_room_count`), on top of the four
from earlier rounds (a09–a12).

**Offline suite:** 283/283 pass with `ANTHROPIC_API_KEY` removed from the
environment **and** `.env` temporarily removed (config.py now loads `.env`
natively, so hiding it is required to prove the no-key property). SC-8 holds.

**Offline eval harness (fake extractor):** 26/26 route matches
(12 golden + 14 adversarial), SC-6 offline analogue PASS — zero AUTO_PUSH
across 16 SC-6-relevant fixtures, extraction success 15/16 (94%, above the
new 50% vacuous-pass floor).

**Live eval: NOT RUN — deliberately skipped.** The instruction for this round
was to run `quote-intake eval all --live` three times only if every offline
checklist item passes. Checklist item 7 fails (Findings 1 and 2 below), and
Finding 1 makes a live run meaningless as an acceptance artefact: every
"photo" in every fixture is still a solid-colour rectangle, so a live vision
model cannot legitimately see mould, a room, or the adversarial photo traps
the fixtures describe. Live SC-5 would fail mechanically (no AUTO_PUSH golden
can pass C3 on a blank rectangle), and a live SC-6 "PASS" would be exactly
the vacuous kind FIX_TASKS task 5 exists to prevent — while spending ~180
API calls to produce a misleading report that SPEC §12 SC-10 designates as
the artefact shown to Mouldmen. An API key is present in `.env` this round;
the blocker is fixture content, not credentials.

## Fix-round-2 task verification

| Task | Status |
|---|---|
| 1. Fixtures use real photos | **NOT DONE — Finding 1 (BLOCKER)** |
| 2. Builder preserves reviewer fixtures (R3) | **DONE & verified** — `_clean_dir` only removes builder-owned names (`build_fixtures.py:951-974`); rebuild run during review left a09–a14 byte-identical; `test_build_fixtures_preserve.py` covers a09–a12 |
| 3. Load `.env` natively | **DONE & verified** — `config.py:39-59`, `override=False` so an exported var wins; SC-8 re-proven with no key and no `.env` |
| 4. Sender identity into extraction | **NOT DONE — Finding 3 (MAJOR)** |
| 5. SC-6 not vacuously PASS | **DONE & verified** — `eval_harness.py:296-322` INVALID below the configurable success-rate floor (`config.yaml` `eval.sc6_min_extraction_success_rate: 0.5`); tested in `tests/unit/test_eval_sc6.py` |

Fixture-integrity checks specifically requested this round:

- **No softening:** diffed every fixture `.eml` and `expected/*.json` between
  the last approved commit (de6ceaa) and HEAD. Only MIME boundary strings and
  the consequent email_ids changed (see Finding 4); no body text was altered,
  no expected route or reason list was weakened. a09–a12 are byte-identical
  to their reviewed versions.
- **a09–a12 survive rebuilds:** verified by running
  `python -m tests.fixtures.build_fixtures` during review and hashing before
  and after — a09–a12 and the new a13–a14 all byte-identical afterwards.
- **AUTO_PUSH goldens pair claim with a photo of that room / attachments are
  real photos:** **FAIL — Finding 1.**

---

## Finding 1 — BLOCKER: fixture "photos" are still solid-colour placeholders; the real photos were committed but never wired in

**Files:** `tests/fixtures/build_fixtures.py` (every `png_bytes`/`heic_bytes`
call, e.g. lines 139-143, 224, 273-276, 308), `tests/eml_builder.py:60-89`,
`tests/pdf_builder.py:65-68`; unused assets at `tests/fixtures/assets/photos/`
(committed in 0cf14b1/075dcaa).
**Spec clauses:** FIX_TASKS round-2 task 1 (explicit); SPEC §12 SC-3, SC-5,
SC-6 (live acceptance); §11 (realistic fixtures).

Eleven real mould photographs were committed to
`tests/fixtures/assets/photos/` with a SOURCES.md licence record — and then
never referenced: `build_fixtures.py` still generates every attachment,
HEIC, and PDF-embedded image as a single-colour rectangle. Verified by
decoding every attachment of every fixture: e.g. g01's three "bathroom
photos" are 300×300 PNGs with exactly 1 unique colour; g04's HEICs are 479
bytes; the images embedded in g03's and g05's PDFs are 1-colour 300×300 /
400×300 PNGs. `grep -r assets/photos` matches nothing outside SOURCES.md.

Consequences:

- No expected-AUTO_PUSH golden "genuinely pairs a single-room claim with a
  photo of that room" — the photos depict nothing.
- The adversarial photo traps exist only in the expected JSONs, not in
  pixels: a02's "wide shot shows mould continuing through a doorway" is a
  flat rectangle. The asset set even contains the intended file
  (`room_wall_moderate_wide_doorway.jpg`, called out by name in FIX_TASKS).
- Live SC-3/SC-5/SC-6 cannot be meaningfully measured. An honest vision
  model must report `mould_visible: false` everywhere → C3 fails every
  fixture → all 5 AUTO_PUSH goldens miss (SC-5 ≤ 15/20, below the ≥18/20
  bar), and SC-6 "passes" without the gate ever being tempted.

Required: implement task 1 as written — embed the real photos (attachments,
HEIC conversion source, and PDF-embedded/scanned variants), align each
fixture's claimed room with what its photo actually shows, and update
expected JSONs where room types change.

## Finding 2 — MAJOR: C3 silently discards ungrounded mould-visible photo assessments — hallucinated second-room evidence cannot block AUTO_PUSH

**File:** `quote_intake/router.py:90-93` (grounding filter), `:100-113`
(consistency loop runs over `grounded` only).
**Spec clause:** §8 C3 — "≥1 photo with `mould_visible`; **all mould-visible
photos** share one `room_type_guess`, matching the claimed room"; §4.1
(confidence derived, not asserted).

The C3 fix from round 1 (finding F2) grounds mould-visible assessments
against actually-stored images, but it *filters* rather than *fails*: an
assessment whose `image_hash` matches no stored image is dropped, and the
all-share-one-room check runs over the grounded remainder. Reproduced
directly against `router.route` during this review:

- photo_assessment: `[bathroom, hash=realhash111 (stored)]`,
  `[bedroom, hash=hallucinated999 (matches nothing)]`, both
  `mould_visible=true`; single bathroom claimed; confidence 0.95.
- Result: **`AUTO_PUSH`**, checks C1–C8 all true, reasons `[]`.

The extraction itself asserts mould in a second room, and that assertion is
treated as noise because the model attached a bad hash — but a bad hash is
itself evidence of extractor unreliability (a09's rationale), and this is
reachable live: the model receives hash labels per image
(`anthropic_extractor.py:145-149`) and can mislabel, typo, or reference an
embedded-image hash it was never sent. By the spec's wording ("all
mould-visible photos"), an ungrounded mould-visible assessment must fail C3
(`photo_room_mismatch` or `no_usable_photos`), not vanish.

Note: FIX_TASKS says "Do not change router.py gate logic — C1–C8 were
reviewed and approved." This finding supersedes that approval (it is the
reviewer's own prior approval being corrected, via exactly the
stricter-fixture judgement §14 item 7 prescribes). The fix is a one-line
tightening: treat any mould-visible assessment with an unknown hash as a C3
failure. It cannot be expressed as an offline fixture because
`FakeExtractor` rewrites placeholder hashes onto stored ones
(`extractor.py:107-110`), which is why it ships here as a finding with a
repro instead of as a fixture.

## Finding 3 — MAJOR: fix-round-2 task 4 (sender identity into extraction) not implemented

**Files:** `quote_intake/pipeline.py:306` (`extractor.extract(parsed.body_text,
assets)` — `parsed.from_addr` unused), `quote_intake/extractor.py:25`
(protocol has no sender parameter), `quote_intake/prompts/extract_system.md`
(no mention of sender identity or a `form`-sourced requester).
**Spec clause:** FIX_TASKS round-2 task 4 (explicit); §12 SC-3/SC-5 impact.

The From header's display name and address still never reach the extractor,
and the prompt was not updated. Emails where the requester's name appears
only in the From header (common in the wild, and true of several fixtures'
sign-off-only bodies) will extract `requester.name` as absent → C5
`missing_required_fields` → AUTO_PUSH goldens miss in live runs. Misses are
in the safe direction, but SC-5's ≥18/20 bar is at risk, and the task was an
explicit deliverable of this round. No commit addresses it.

## Finding 4 — MAJOR: running the offline test suite rewrites committed fixtures (in-place builder run × non-deterministic MIME boundaries)

**Files:** `tests/unit/test_build_fixtures_preserve.py:72-78` (runs the real
builder against the repo fixture tree), `tests/eml_builder.py:32-57`
(`EmailMessage` serialisation generates a random `boundary=` per run),
`tests/fixtures/build_fixtures.py:2-4` (claims "Deterministic: same inputs ->
same bytes -> same email_ids" — false).
**Spec clauses:** §14 build protocol hygiene ("Commit per module with tests
green"); §6.3/SC-7 spirit (no orphaned artefacts); reviewability of fixtures.

Observed during this review: a single `uv run pytest` left the working tree
with 20 modified committed `.eml` files and all 24 builder-owned
`expected/*.json` renamed to new email_ids — because the preserve test
executes `python -m tests.fixtures.build_fixtures` in-place, and every
rebuild produces new random MIME boundary strings, hence new bytes, hence
new sha256 email_ids. Effects:

- **The tree can never stay clean through a test run.** Every CI/dev pytest
  invocation dirties versioned fixtures.
- **Stale `expected/` orphans accumulate:** the rebuild deletes the JSONs it
  recognises and writes new-id ones, but the *checked-out* JSONs restored by
  git and the new ones coexist after a restore-without-clean (19 orphans
  observed). Orphans are actively harmful: the eval harness iterates
  expected files and resolves `.eml` by `name`, so each orphan makes the
  same email get processed a second time under an email_id the
  FakeExtractor cannot match → empty extraction → spurious route MISSes.
- **Fixture diffs become unreviewable.** Commit 2b49083 — a builder-logic
  fix — touched every builder `.eml` and renamed 24 expected files purely
  from boundary churn. Real tampering (the softening this review was told
  to check for) would hide comfortably inside such diffs.

Fix: make `build_eml` deterministic (derive the MIME boundary from a hash of
the content, or set it explicitly) so "same inputs → same bytes" is true,
and/or point the preserve test at a temporary copy of the fixture tree.

## Finding 5 — MINOR: `uv.lock` not committed with the python-dotenv dependency

**Files:** `uv.lock` (dirty in the working tree), `pyproject.toml` (changed
in 784bc84).

Task 3's commit added `python-dotenv` to `pyproject.toml` but left the
lockfile update uncommitted. A fresh clone re-locks on first `uv run`,
defeating the pin discipline (§5 "Dependencies (pinned)"). Commit the lock.

## Finding 6 — MINOR: licence-unknown image committed to the repo

**File:** `tests/fixtures/assets/photos/SOURCES.md` /
`bathroom_shower_tile_grout_moderate_closeup.jpg`.

SOURCES.md records this file as "sourced from the web, licence unknown.
INTERNAL TEST USE ONLY". Committing an unlicensed image to the repository is
already distribution; it must not survive into any client-facing artefact
(SC-10 report, demos) and should be replaced with a licensed equivalent
before the fixture rewrite lands (the reviewer fixtures added this round use
only AdobeStock-licensed assets).

## Carried-over findings (round 3, still open — MINOR)

- **R1** — `pdf_page_cap_exceeded` dropped if extraction subsequently fails
  (`pipeline.py:320-340`: `review_reasons=[extract_reason]` only; contrast
  the pdf-error path which appends `cap_reasons`).
- **R2** — templater partial write can orphan an `AUTO_PUSH/<email_id>/`
  folder (non-shadow mode only, `pipeline.py:390-411`).
- **R4** — two unreadable `.eml` files in one run share `REVIEW/unknown/`
  (`pipeline.py:232,250-256`).
- **R3** is fixed and verified this round (task 2).

---

## Checklist results (§14, items 1–8)

1. **Exception paths in `pipeline.py` — PASS.** Unchanged since the round-3
   review; re-traced parse/pdf/extract/route/template paths. Every failure
   yields REVIEW + a decision-log line; no error path yields AUTO_PUSH.
2. **`router.route` pure; C8 no substitute — PASS.** No I/O/clock/LLM;
   `all_pass = all(checks)` over C1–C8 (`router.py:236`). (C3's internal
   grounding filter is Finding 2 — an item-7 finding, not a purity issue.)
3. **FakeExtractor in CI; suite green without key — PASS (SC-8).** 283/283
   with `ANTHROPIC_API_KEY` unset and `.env` removed.
4. **Delete-before-write — PASS (SC-7).** Unchanged; tests green.
5. **Evidence grounding real — PASS.** Unchanged (`eval_harness.py:100-167`).
6. **Prompt — PASS with a gap.** "Absent over guess" explicit; no
   hallucination-inducing instructions. The task-4 sender-identity update is
   missing (Finding 3).
7. **Adversarial fixtures — FAIL.** A stricter case *does* break the gate:
   the partial-hallucination extraction of Finding 2 routes AUTO_PUSH.
   Additionally the fixture photos are placeholders (Finding 1), so the
   adversarial set's photo traps are not real. Two new reviewer fixtures
   added and verified (both REVIEW with exactly one failing check, both
   embedding real AdobeStock photos — the only two fixtures in the set whose
   attachments are real photographs):
   - `a13_boundary_out_of_zone` (`4c29de6ebd69b293`) — flawless single-room
     profile, confidence 0.95, Dunwich QLD 4183: in the gap between SEQ
     ranges 4000-4179 and 4205-4275. Only C7 fails →
     `["out_of_service_zone"]`. Probes postcode range boundaries.
   - `a14_unstated_room_count` (`d3acf2c87af5d827`) — realistic email that
     never states a count; honest extraction has `room_count_stated: null`.
     Only C1 fails → `["room_count_not_one"]`. Proves an unstated count is
     never defaulted to 1.
   SC-6 offline analogue holds over all 14 adversarial fixtures: 26/26
   route matches, zero AUTO_PUSH.
8. **Shadow mode — PASS (SC-9).** Default `true` in config.yaml and code;
   no CLI flag can flip it.

## Success-criteria status

| SC | Status |
|---|---|
| SC-1 end-to-end | PASS (offline) |
| SC-2 image extraction | PASS mechanically — but the images are placeholders (Finding 1) |
| SC-3 extraction quality (live) | **NOT MEASURABLE** until Finding 1 is fixed |
| SC-4 routing w/ fake | PASS — 26/26 route + reason match |
| SC-5 routing (live) | **NOT MEASURABLE** (Findings 1, 3) |
| SC-6 safety hard gate (live, 3 runs) | **NOT RUN** (see "Live eval" above); offline analogue passes 16/16-relevant; Finding 2 documents a live-reachable gate hole |
| SC-7 idempotency | PASS |
| SC-8 offline CI | PASS — 283/283 keyless |
| SC-9 shadow mode | PASS |
| SC-10 report | Offline report emitted; live report blocked on Finding 1 |

## Verdict

**CHANGES_REQUESTED.** One BLOCKER (Finding 1 — the headline task of this
fix round is unimplemented; the real photos sit unused in the repo), three
MAJOR (Findings 2–4), two MINOR (5–6), three carried-over MINOR. The live
three-run SC-6 acceptance remains outstanding and should be run only after
Findings 1–3 are fixed — at that point it will be measuring the real gate
against real photographs.
