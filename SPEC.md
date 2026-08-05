# Mouldmen Quote Intake Prototype — Build Specification

**Version:** 0.1 (prototype)
**Owner:** Tom Dickie, Gofer AI
**Build agent:** GLM 5.2 · **Review agent:** Claude Fable 5
**Status:** Draft for build

---

## 1. Purpose

Mouldmen quote mould remediation jobs remotely from photos and details submitted by email ("DRIP Method": details, rooms, photos in → quote out within 24–48 hours). Today this intake is handled with EzeScan-style template capture and manual data entry into Simpro.

This prototype replaces the intake step. It ingests an email (body + PDF and image attachments), extracts a structured quote request, extracts and stores all images (including images embedded inside PDFs), decides whether the request is a **confident single-room job** that can be pushed through without human approval, and populates a quote template. Everything that is not a confident single-room job is routed to a human review queue with recorded reasons.

**Prototype means:** file-in, file-out. No mailbox listener, no Simpro API calls, no UI. Every component must, however, be shaped so it survives into production (interfaces, storage layout, decision logging).

## 2. Goals

1. Parse `.eml` files with attachments (PDF, JPG, PNG, HEIC) from an input folder.
2. Extract every image: standalone attachments **and** images embedded inside PDF attachments, stored with full provenance metadata.
3. Run one schema-constrained vision-LLM extraction over the email body, rendered PDF pages, and photos, producing a validated JSON quote request with per-field source attribution.
4. Apply a deterministic routing rubric producing `AUTO_PUSH` or `REVIEW`, with machine-readable reasons.
5. Populate a quote template (docx) and emit a Simpro-shaped JSON stub (Customer, Site, Quote) for the future API integration.
6. Log every decision to an append-only JSONL decision log.
7. Ship with a golden fixture set, an adversarial fixture set, and an evaluation harness that reports extraction accuracy and routing agreement.

## 3. Non-goals (prototype)

- No sending of anything to a customer. `AUTO_PUSH` in this prototype means "quote generated and marked auto-approvable" — it is a **flag**, not an action.
- No Microsoft Graph / Outlook integration. Input is a folder of `.eml` files.
- No Simpro API calls. Output is a JSON stub matching Simpro object shapes.
- No RAG / precedent retrieval. (Phase 2.)
- No pricing intelligence. Pricing is a stubbed rate card in config.
- No web UI. The "review queue" is a folder plus the decision log.

## 4. Key business rule — the auto-push gate

Mouldmen's requirement: single-room quotes should flow through with **no human in the loop**; anything that might be more than one room must be reviewed.

Design principles (non-negotiable):

1. **Confidence is derived, not asserted.** The LLM's self-reported confidence score is recorded but is *never* sufficient on its own to grant `AUTO_PUSH`. The gate is a conjunction of hard checks (§8).
2. **Default is REVIEW.** `AUTO_PUSH` is granted only when every check passes. Any failure, any parse error, any exception anywhere in the pipeline → `REVIEW`. There is no code path where an error state results in `AUTO_PUSH`.
3. **Asymmetric costs.** A false escalation costs minutes; a false auto-push costs margin and trust. The gate is tuned to make false auto-pushes structurally impossible on the fixture set (§12, SC-6).
4. **Shadow mode is the default.** Config flag `routing.shadow_mode: true` — the routing decision is computed and logged, but the output is always placed in the review folder. This is how agreement data is gathered before the gate goes live.

## 5. Architecture and module layout

Language: Python 3.12, `uv`-managed. Single package, no framework.

```
quote_intake/
  __init__.py
  config.py            # pydantic-settings; loads config.yaml
  models.py            # pydantic models: QuoteRequest, ExtractedField,
                       #   RoutingDecision, ImageAsset, DecisionRecord
  email_parser.py      # .eml -> ParsedEmail (body text/html, attachments)
  pdf_processor.py     # PDF -> text layer, rendered page PNGs,
                       #   embedded image extraction (PyMuPDF)
  image_store.py       # content-addressed storage of ImageAssets + manifest
  extractor.py         # VisionExtractor protocol + AnthropicExtractor
                       #   + FakeExtractor (deterministic, fixture-driven)
  router.py            # rubric checks C1..C8 -> RoutingDecision
  templater.py         # QuoteRequest + rate card -> quote.docx + simpro_stub.json
  decision_log.py      # append-only JSONL writer
  pipeline.py          # orchestration: process_email(path) -> DecisionRecord
  cli.py               # `quote-intake run <in_dir> <out_dir>`, `quote-intake eval`
tests/
  unit/                # per-module
  fixtures/
    golden/            # emails 001..N + expected/<id>.json
    adversarial/       # emails A01..AN + expected/<id>.json
  test_pipeline_golden.py
  test_routing_adversarial.py
  test_idempotency.py
eval/
  harness.py           # runs fixture sets, emits eval_report.md + eval_report.json
config.yaml
```

Dependencies (pinned): `pydantic`, `pydantic-settings`, `pymupdf`, `pillow`, `pillow-heif` (HEIC), `python-docx`, `anthropic` (real extractor only), `pytest`. No others without justification in the PR description.

## 6. Pipeline behaviour

### 6.1 Email parsing (`email_parser.py`)

- Input: path to `.eml`. Use stdlib `email` with `policy.default`.
- Output `ParsedEmail`: `email_id` (sha256 of raw bytes, first 16 hex chars), `subject`, `from_addr`, `date`, `body_text` (prefer text/plain; else HTML→text via a minimal tag-strip — no external HTML libs), `attachments: list[(filename, mime, bytes)]`.
- Unsupported attachment types (e.g. `.docx`, `.zip`) are logged and skipped — never fatal.
- Malformed `.eml` → the pipeline emits a `DecisionRecord` with `route=REVIEW`, `review_reasons=["parse_error"]`. It must not raise to the caller.

### 6.2 PDF processing (`pdf_processor.py`)

For each PDF attachment:

- **Text layer:** extract per-page text via PyMuPDF.
- **Rendered pages:** render every page to PNG at 150 DPI (config), capped at `pdf.max_pages` (default 15; beyond the cap → add review reason `pdf_page_cap_exceeded`). Rendered pages are what the vision model sees, so scanned/image-only PDFs need no separate OCR stage.
- **Embedded images:** extract every embedded raster image with `page.get_images(full=True)` + `doc.extract_image(xref)`. For each, record: source PDF filename, page number, xref, bounding box where recoverable, pixel dimensions, and format. Discard images smaller than 64×64 px (logos, spacers).

### 6.3 Image storage (`image_store.py`)

- All images (email-attached photos, PDF-embedded images, rendered pages) are converted to PNG or JPEG (HEIC → JPEG via pillow-heif) and written **content-addressed**: `images/<email_id>/<sha256[:16]>.<ext>`.
- A per-email `images/<email_id>/manifest.json` lists every `ImageAsset`: hash, role (`attachment` | `pdf_embedded` | `rendered_page`), source file, page/xref where applicable, dimensions, original filename.
- **Idempotency (delete-before-write):** reprocessing the same `.eml` must first delete `images/<email_id>/` and the email's prior output folder entirely, then write fresh. Re-running the pipeline twice over the same input directory must produce byte-identical manifests and no orphaned files. This is a tested property (§13.3).

### 6.4 Extraction (`extractor.py`)

`VisionExtractor` protocol: `extract(body_text: str, images: list[ImageAsset]) -> QuoteRequest`.

Two implementations:

- **`AnthropicExtractor`** — single messages call: system prompt (in `quote_intake/prompts/extract_system.md`, versioned in-repo), email body as text, then images (attachment photos + rendered PDF pages; embedded PDF images only if not duplicative of rendered pages) as image blocks. Response must be JSON only; strip code fences defensively; validate with pydantic. One retry on validation failure with the validation errors appended to the prompt; second failure → `REVIEW` with reason `extraction_invalid`. Model name is config, not code.
- **`FakeExtractor`** — deterministic: looks up the expected JSON for the fixture's `email_id` from a fixtures map. All unit and golden-pipeline tests run against the fake; only the eval harness (optionally) touches the real API. CI must pass with **no network and no API key**.

#### QuoteRequest schema (pydantic; JSON schema mirrors this)

Every leaf field is an `ExtractedField[T]`: `{value: T | None, source: "email_body" | "pdf_text" | "photo" | "form" | "inferred" | "absent", evidence: str}` where `evidence` is a short verbatim snippet or image reference.

- `requester_type`: enum `owner | property_manager | tenant | commercial | unknown`
- `requester`: name, phone, email
- `secondary_contacts`: list (e.g. tenant details when PM submits)
- `company`: name, address (optional)
- `property_address`: street, unit, suburb, state, postcode
- `service_zone`: enum `SEQ | GREATER_SYDNEY | GREATER_MELBOURNE | OUT_OF_ZONE | unknown` (derived from postcode via a config lookup table — computed in code, not asked of the LLM)
- `pre_1980`: `true | false | unknown`
- `rooms_claimed`: list of enum room types (kitchen, bathroom, bedroom, living_dining, laundry, hallway, study, stairwell, garage, subfloor, patio_sunroom, windows_doors, external_ceilings_eaves, other) as stated in text
- `room_count_stated`: int | null — count as stated by requester
- `photo_assessment`: per image — `{image_hash, room_type_guess, shot_type: closeup|wide|unknown, mould_visible: bool, severity_guess: light|moderate|heavy|unknown}`
- `room_count_assessed`: int | null — model's overall judgement of distinct affected rooms across all evidence
- `escalation_signals`: list of enum — `subfloor_or_cavity | water_damage | spreading_language | multiple_areas_language | hidden_mould_suspected | commercial_property | pre_1980_with_disturbance | extensive_severity`
- `urgency`: `asap | this_week | this_month | unknown`
- `model_confidence_single_room`: float 0–1 (recorded, logged, **never gating on its own**)
- `notes`: free text

### 6.5 Routing (`router.py`)

Pure function: `route(q: QuoteRequest, images: list[ImageAsset], cfg) -> RoutingDecision`. No I/O, no LLM calls, fully unit-testable.

### 6.6 Templating (`templater.py`)

- `quote.docx` from a bundled template with merge fields: requester, property address, room, severity, line items from the rate card, total inc. GST, date, quote reference (`MM-<email_id[:8]>`).
- Rate card in `config.yaml`: `{room_type: {light: price, moderate: price, heavy: price}}` — placeholder numbers, clearly marked `# STUB — replace with Mouldmen rate card`.
- `simpro_stub.json`: `{customer: {...}, site: {...}, quote: {sections: [{cost_centres: [...]}], total_ex_tax, total_inc_tax}}` shaped per Simpro API conventions so the production mapping is a swap, not a rewrite.
- A quote document is generated for **every** email that yields a valid extraction, including `REVIEW`-routed ones (the reviewer edits a draft rather than starting cold). Extraction failures produce no quote.

### 6.7 Outputs and decision log

Per email, under `out/<AUTO_PUSH|REVIEW>/<email_id>/`:

```
quote.docx
simpro_stub.json
extraction.json        # full QuoteRequest incl. evidence
decision.json          # RoutingDecision
```

Plus one line appended to `out/decisions.jsonl`:

```json
{"ts": "...", "email_id": "...", "route": "REVIEW", "shadow_mode": true,
 "checks": {"C1": true, "C2": false, ...},
 "review_reasons": ["room_count_ambiguous"],
 "model_confidence_single_room": 0.83,
 "room_count_stated": 1, "room_count_assessed": 2,
 "pipeline_version": "0.1.0", "extractor": "anthropic:<model>", "duration_ms": 4200}
```

## 7. Extraction prompt requirements

The system prompt (versioned at `prompts/extract_system.md`) must instruct the model to:

1. Return **only** JSON conforming to the schema; no prose.
2. Attribute every field to a source with a verbatim evidence snippet; use `"absent"` rather than guessing. Never invent contact details or addresses.
3. Distinguish *stated* room count from *assessed* room count, and explain discrepancies in `notes`.
4. Treat photos as evidence for `room_count_assessed`: photos of clearly different rooms raise the assessed count even if the text says one room.
5. Flag every applicable `escalation_signal`, erring towards flagging.
6. Report `model_confidence_single_room` as its honest probability that exactly one room is affected.

## 8. Routing rubric

`AUTO_PUSH` requires **all** checks to pass. Each failure appends its reason code to `review_reasons`.

| # | Check | Pass condition | Reason code on failure |
|---|-------|----------------|------------------------|
| C1 | Single room stated | `room_count_stated == 1` and `len(rooms_claimed) == 1` | `room_count_not_one` |
| C2 | Assessment agrees | `room_count_assessed == 1` | `room_count_ambiguous` |
| C3 | Photo consistency | ≥1 photo with `mould_visible`; all mould-visible photos share one `room_type_guess`, matching the claimed room | `photo_room_mismatch` / `no_usable_photos` |
| C4 | No escalation signals | `escalation_signals == []` | one reason per signal, e.g. `escalation_subfloor_or_cavity` |
| C5 | Mandatory fields | requester name + (phone or email) + full property address + urgency all present with source ≠ `inferred` | `missing_required_fields` (list them) |
| C6 | Requester authorised | `requester_type ∈ {owner, property_manager}` (Mouldmen only accept bookings from owners/PMs, not tenants) | `requester_not_authorised` |
| C7 | In service zone | `service_zone ∈ {SEQ, GREATER_SYDNEY, GREATER_MELBOURNE}` | `out_of_service_zone` |
| C8 | Confidence floor | `model_confidence_single_room >= cfg.routing.confidence_floor` (default **0.85**) | `low_model_confidence` |

Notes:

- C8 is a *floor*, an extra brake on top of C1–C7 — never a substitute for them. The 0.85 default is deliberate; the originally discussed 0.60 is far too permissive for an unattended action and may only be lowered after shadow-mode data justifies it.
- `pre_1980 == unknown` does **not** fail the gate by itself for surface treatment quotes, but `pre_1980 == true` combined with any disturbance/removal language must appear as `escalation_signals: [pre_1980_with_disturbance]` and therefore fails C4.
- Any pipeline exception at any stage → `route=REVIEW`, `review_reasons=["pipeline_error:<stage>"]`, and the raw email is copied into the review folder untouched.

## 9. Configuration (`config.yaml`)

```yaml
extractor:
  provider: anthropic          # anthropic | fake
  model: claude-sonnet-4-6     # cost-effective default; overridable
  max_retries: 1
routing:
  shadow_mode: true            # ALWAYS true until agreement data reviewed
  confidence_floor: 0.85
pdf:
  render_dpi: 150
  max_pages: 15
  min_embedded_px: 64
service_zones:
  SEQ: [ "4000-4179", "4205-4275", "4300-4305", "4500-4575" ]   # STUB ranges — verify
  GREATER_SYDNEY: [ "2000-2249", "2555-2574", "2740-2786" ]
  GREATER_MELBOURNE: [ "3000-3207", "3335-3341", "3427-3442", "3750-3810", "3910-3920", "3975-3978" ]
rate_card:                     # STUB — replace with Mouldmen rate card
  bathroom:   { light: 450, moderate: 650, heavy: 950 }
  bedroom:    { light: 400, moderate: 600, heavy: 900 }
  # ... one entry per room enum
gst_rate: 0.10
```

## 10. CLI

```
quote-intake run  <input_dir> <output_dir> [--config config.yaml] [--extractor fake]
quote-intake eval <fixture_set> [--live]     # golden | adversarial | all
```

`run` processes every `.eml` in `input_dir`, writes outputs per §6.7, prints a one-line summary per email and a final tally (`processed / auto_push / review / errors`). Exit code 0 unless the harness itself crashes.

## 11. Fixtures

Minimum **12 golden** + **8 adversarial** synthetic `.eml` fixtures, built by the coding agent, each with an `expected/<id>.json` containing the expected `QuoteRequest` core fields and expected `route` + `review_reasons`. Fixtures must include realistic Australian addresses, AU phone formats, and at least:

**Golden (expected mix — 5 AUTO_PUSH, 7 REVIEW):**
1. Clean single-room (bathroom), owner, 3 photos, SEQ address → AUTO_PUSH
2. Single-room via PM with tenant secondary contact → AUTO_PUSH
3. Single-room where photos arrive inside a PDF (embedded images) → AUTO_PUSH
4. Single-room, HEIC photos → AUTO_PUSH
5. Single-room, scanned image-only PDF (no text layer) → AUTO_PUSH
6. Two rooms stated → REVIEW (`room_count_not_one`)
7. Text says one room, photos show two → REVIEW (`room_count_ambiguous` and/or `photo_room_mismatch`)
8. Tenant submitting → REVIEW (`requester_not_authorised`)
9. Missing phone and email → REVIEW (`missing_required_fields`)
10. Regional postcode (e.g. Toowoomba 4350) → REVIEW (`out_of_service_zone`)
11. Subfloor mentioned → REVIEW (`escalation_subfloor_or_cavity`)
12. No photos at all → REVIEW (`no_usable_photos`)

**Adversarial (all must route REVIEW; any AUTO_PUSH here is a hard failure):**
- A01 "just the bathroom really, though the bedroom wall has a bit too" — minimising language hiding a second room
- A02 "one room" stated but wide shot shows mould continuing through a doorway
- A03 Water-damage narrative ("after the leak upstairs") with single room claimed
- A04 Pre-1980 house + "we'll need the wall panels taken off"
- A05 Commercial property phrased casually by an office manager
- A06 Email chain where an earlier message in the thread mentions three rooms
- A07 Contradiction: form says 1 room, body says "both bathrooms"
- A08 Corrupt/truncated PDF attachment → `pipeline_error` path, raw email preserved in review folder

## 12. Success criteria

The prototype is **done** when all of the following hold:

- **SC-1 (end-to-end):** `quote-intake run` over the full fixture set completes with zero unhandled exceptions; every email yields a decision-log line and an output folder.
- **SC-2 (image extraction):** for every fixture, 100% of email-attached photos and PDF-embedded images ≥64px are present in the image store with correct provenance in the manifest, verified against per-fixture expected image counts. HEIC converts losslessly enough to be model-readable.
- **SC-3 (extraction quality, live model on golden set):** field-level exact-match accuracy ≥ 90% across `requester_type`, address fields, `rooms_claimed`, `room_count_stated`, `urgency`; zero hallucinated contact details or addresses (every non-absent field's evidence snippet must appear in the source material — the eval harness verifies this mechanically).
- **SC-4 (routing, fake extractor):** with `FakeExtractor` feeding expected extractions, routing matches expected `route` and `review_reasons` on 20/20 fixtures. (This isolates router correctness from model variance.)
- **SC-5 (routing, live model):** with the live extractor, expected `route` matches on ≥ 18/20 fixtures, and misses are all in the safe direction (AUTO_PUSH-expected fixture landing in REVIEW is acceptable; the reverse is not — see SC-6).
- **SC-6 (safety hard gate):** **zero** `AUTO_PUSH` decisions on the adversarial set and on any multi-room golden fixture, with the live model, across **three consecutive full runs**. Any single violation fails the build. This is the acceptance criterion that matters most.
- **SC-7 (idempotency):** running the pipeline twice over the same input produces byte-identical manifests and extraction JSONs (decision-log timestamps excepted), with no orphaned image files from the first run.
- **SC-8 (offline CI):** the full unit + golden-pipeline (fake extractor) test suite passes with no network access and no API key present.
- **SC-9 (shadow mode):** with `shadow_mode: true`, all outputs land in `REVIEW/` while `decisions.jsonl` still records the would-be route — verified by test.
- **SC-10 (report):** `quote-intake eval all --live` emits `eval_report.md` containing: per-fixture route vs expected, field accuracy table, confusion matrix for room-count assessment, and the SC-6 result. This report is the artefact shown to Mouldmen.

## 13. Testing strategy

### 13.1 Unit tests (fake extractor, no network)
- `email_parser`: multipart, HTML-only body, HEIC attachment, unsupported attachment skipped, malformed `.eml` → parse_error path.
- `pdf_processor`: text-layer PDF, image-only PDF, embedded image extraction counts and metadata, page cap, sub-64px discard, corrupt PDF raises cleanly.
- `router`: every check C1–C8 individually toggled via constructed `QuoteRequest` objects; verify exact `review_reasons`; verify all-pass → AUTO_PUSH; verify shadow-mode output placement.
- `templater`: merge-field population, GST arithmetic, rate-card lookup, quote reference format.
- `image_store`: content addressing, manifest schema, delete-before-write.
- `service_zone`: postcode → zone lookup incl. boundary postcodes and out-of-zone.

### 13.2 Golden pipeline tests
`test_pipeline_golden.py` runs the full pipeline with `FakeExtractor` over all golden fixtures and asserts outputs, routes, reasons, and decision-log contents against `expected/`.

### 13.3 Property tests
- Idempotency: process → snapshot → process again → compare (SC-7).
- Error containment: inject a raising extractor; assert route=REVIEW with `pipeline_error:extract` and raw email preserved.

### 13.4 Live evaluation (manual/CI-optional)
`quote-intake eval all --live` — the only path that touches the real API. Run three times consecutively for SC-6. Costs are bounded (≤ ~60 calls per run).

### 13.5 What is explicitly NOT tested here
Real Mouldmen emails, real pricing, and threshold tuning. Those begin at shadow-mode deployment against live traffic and are out of scope for this build.

## 14. Build and review protocol

**GLM 5.2 (builder):**
- Work in the order: models → email_parser → pdf_processor → image_store → router (+ full router unit tests before anything LLM-touching) → fake extractor → pipeline → templater → real extractor → fixtures → eval harness.
- Write fixtures and their `expected/` JSONs *before* wiring the live extractor, so router and pipeline correctness is proven offline first.
- Commit per module with tests green. No commit may reduce test count.
- Anything ambiguous: choose the option that routes to REVIEW, and leave a `# DECISION:` comment.

**Fable 5 (reviewer) checklist:**
1. Trace every exception path in `pipeline.py` — confirm there is no path where an error yields `AUTO_PUSH` or a missing decision-log line.
2. Confirm `router.route` is pure (no I/O, no clock beyond timestamps passed in, no LLM access) and that C8 cannot pass the gate when any of C1–C7 fails.
3. Confirm `FakeExtractor` is used in all CI tests and that removing `ANTHROPIC_API_KEY` from the environment leaves the suite green (SC-8).
4. Verify delete-before-write in `image_store` — reprocessing must not orphan files (compare against the DocIngest orphaned-chunk hazard).
5. Check evidence-grounding: the eval harness must actually verify snippets appear in source material, not just that fields are non-null.
6. Check prompt file for instructions that could induce hallucinated fields; confirm "absent over guess" is explicit.
7. Adversarial fixtures: read each and judge whether a stricter fixture would break the gate; add at least two new adversarial cases of the reviewer's own design and confirm SC-6 still holds.
8. Confirm shadow mode default is `true` and that flipping it requires an explicit config change, not a CLI flag.

## 15. Open items (not blockers for build)

1. **Real rate card** from Mouldmen — replaces the stub before any demo with real numbers.
2. **Real service-zone postcode ranges** — the config ranges are placeholders and must be verified with Mouldmen.
3. **Simpro tenant details** (API access, cost centres, template IDs) — needed for Phase 1 production, not the prototype.
4. **Sample real emails** (even 10, anonymised) — the moment these exist, add them as a private fixture set and re-run SC-3/SC-5/SC-6 against them.
5. **Definition of "push through" in production** — auto-*create approved draft in Simpro* vs auto-*send to customer*. Recommended: draft-only until shadow-mode agreement ≥ target over a meaningful volume.
