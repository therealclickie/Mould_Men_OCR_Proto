# Fix round 2 — tasks

1. Fixtures use real photos. tests/fixtures/assets/photos/ contains real mould
   images. Update build_fixtures.py to embed these as attachments instead of
   generating solid-colour placeholders, and adjust each fixture's email text
   so the claimed room matches what the photo actually shows (the photos are
   named by what is visible; do not claim "bathroom" for a photo that shows a
   generic wall). Expected-AUTO_PUSH goldens must pair a single-room claim with
   a close-up photo of that room. a02_wide_shot_doorway must use
   room_wall_moderate_wide_doorway.jpg. Wide/heavy images belong with
   multi-room or escalation fixtures, not the clean AUTO_PUSH cases.
   Update expected/*.json where the room type changes.

2. Finding R3: build_fixtures.py must not delete fixture files it did not
   generate. Preserve reviewer-authored fixtures (a09-a12) or fail loudly.

3. Load .env natively. config.py should read ANTHROPIC_API_KEY from a .env
   file in the repo root if present (python-dotenv), so the pipeline does not
   depend on a session environment variable. SC-8 must still pass: the offline
   suite runs green with no key available from either source.

4. Pass the sender identity into extraction. The From header's display name
   and address are currently not given to the extractor, so requester_name
   comes back absent on most fixtures. Supply them as an extraction input with
   source "form", and update the prompt accordingly.

5. Eval harness must not report SC-6 PASS vacuously. If the extraction success
   rate is 0% (or below a configurable floor), the report must state SC-6 as
   INVALID/UNMEASURED, not PASS.

Do not weaken or delete any existing test, including a09-a12. Do not change
router.py gate logic — C1-C8 were reviewed and approved.