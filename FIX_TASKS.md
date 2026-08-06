# Fix round 3 - tasks

Rounds 1-2 completed tasks 2, 3, 5 of the previous list (reviewer-fixture
preservation, native .env loading, non-vacuous SC-6). REVIEW_FINDINGS.md
(round 2, CHANGES_REQUESTED) documents the outstanding findings - read it in
full; its findings take priority where they overlap with the tasks below.

1. REAL PHOTOS INTO FIXTURES (round-2 Finding 1, the headline task -
   still unimplemented). tests/fixtures/assets/photos/ contains real mould
   images, named by what is visible in them. Update build_fixtures.py to embed
   these as attachments instead of generating solid-colour placeholders, and
   adjust each fixture's email text so the claimed room matches what the photo
   actually shows (do not claim "bathroom" for a photo of a generic wall;
   bathroom fixtures use bathroom_shower_tile_grout_moderate_closeup.jpg or
   bathroom_ceiling_heavy_wide.jpg). Expected-AUTO_PUSH goldens must pair a
   single-room claim with a close-up photo of that room.
   a02_wide_shot_doorway must use room_wall_moderate_wide_doorway.jpg.
   Wide/heavy images (room_wall_heavy_wide_window, wall_skirting_heavy_wide,
   bathroom_ceiling_heavy_wide) belong with multi-room or escalation fixtures,
   never the clean AUTO_PUSH cases. Convert one AUTO_PUSH golden's photos to
   genuine HEIC in the build script so the HEIC path is really exercised.
   Update expected/*.json wherever room types change. Preserve reviewer
   fixtures a09-a14 (the build script must not delete or regenerate them).

2. CLOSE THE GATE HOLE (round-2 Finding 2 - the live-reachable gate hole
   documented in REVIEW_FINDINGS.md). Read the finding, implement the fix it
   describes, and add a regression test that fails on the old behaviour.

3. FIX ROUND-2 FINDING 3 as documented in REVIEW_FINDINGS.md.

4. SENDER IDENTITY FROM THE FROM HEADER. The From header's display name and
   address are not currently given to the extractor, so requester_name comes
   back absent on most fixtures. email_parser already captures from_addr;
   also capture the display name. Supply both to the extractor as an input
   with source "form", update the extraction prompt accordingly, and update
   fixtures/expected JSONs where requester fields change.

5. DRAFT INTEGRATION PAYLOAD OUTPUT. Alongside simpro_stub.json, the
   templater emits private_quote_request.json per email: a draft of the
   downstream system's PrivateQuoteRequest shape. Fields: firstName, lastName
   (split from requester name), email, phone, streetAddress, suburb, state,
   postcode, role (owner|property_manager|tenant|commercial, default owner),
   companyName (when PM/commercial), pm*/tenant* contact fields when present,
   visibleMould (true when any photo_assessment has mould_visible),
   rooms: [{roomType, locations: [], hasWaterLeak}] mapped from rooms_claimed
   and escalation signals, smellInOtherRooms, recentLeaks, pre1980, urgency,
   extraNotes (MUST begin with the routing decision and confidence, e.g.
   "Automated intake - route: REVIEW; confidence single-room: 0.82; reasons:
   ..."), requestId (the email_id - deterministic per email), and
   photoPaths: [] (left empty; staging is out of scope). Mark clearly in code
   comments that this shape mirrors an external contract and is DRAFT pending
   integration answers. Validation errors in mapping must never fail the
   pipeline - fall back to omitting the file and logging a reason.

6. Round-2 MINOR findings R1 (page-cap reason dropped when extraction also
   fails), R2 (templater partial write can orphan an AUTO_PUSH folder when
   shadow mode is off), and R4 (two unreadable .eml files collide on
   REVIEW/unknown/) - fix each with a regression test.

Do not weaken or delete any existing test, including adversarial fixtures
a09-a14. Do not change the C1-C8 gate logic in router.py except as required
by task 2's documented finding. Do not run 'quote-intake eval --live'.
