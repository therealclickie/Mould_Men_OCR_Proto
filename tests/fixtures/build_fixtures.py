"""Generate the golden + adversarial fixture .eml files and expected/ JSONs.

Run:  python -m tests.fixtures.build_fixtures
(or via the CLI). Deterministic: same inputs -> same bytes -> same email_ids
(reviewer finding 4 — the MIME boundary is pinned to a content hash so a
rebuild reproduces committed fixtures byte-for-byte).

Each fixture produces:
  tests/fixtures/<set>/<id>.eml
  tests/fixtures/<set>/expected/<email_id>.json
    { "email_id": ..., "quote_request": {...}, "expected_route": ...,
      "expected_review_reasons": [...], "expected_image_count": ... }

The quote_request is what FakeExtractor returns for that email_id.

The fixture tree root defaults to ``tests/fixtures`` under the repo root but
can be overridden with the ``FIXTURES_ROOT`` env var, so the preserve test can
run the builder against a temporary copy without rewriting committed fixtures
(reviewer finding 4).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from tests.eml_builder import build_eml
from tests.pdf_builder import (
    text_pdf,
    image_only_pdf,
    pdf_with_embedded_images,
)

from quote_intake.config import load_settings, lookup_service_zone
from quote_intake.models import (
    Address,
    Company,
    Contact,
    EscalationSignal,
    ExtractedField,
    PhotoAssessment,
    QuoteRequest,
    RequesterType,
    RoomType,
    ServiceZone,
    Source,
    Urgency,
)

ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_FIXTURES = ROOT / "tests" / "fixtures"
# Allow the preserve test (and any caller) to build into a temp copy so a
# pytest run never rewrites committed fixtures (reviewer finding 4).
_FIXTURES_ROOT = Path(os.environ.get("FIXTURES_ROOT", _DEFAULT_FIXTURES))
GOLDEN_DIR = _FIXTURES_ROOT / "golden"
ADV_DIR = _FIXTURES_ROOT / "adversarial"

# Names this script generates. _clean_dir only removes these so that
# reviewer-authored fixtures (a09-a12 and any future additions) are preserved
# across rebuilds (FIX_TASKS finding R3). Anything else in the dir is left
# untouched — the builder must not delete files it did not generate.
BUILDER_GOLDEN_NAMES = {
    "g01_clean_bathroom_owner", "g02_pm_with_tenant", "g03_photos_in_pdf",
    "g04_heic_photos", "g05_scanned_pdf", "g06_two_rooms_stated",
    "g07_text_one_photos_two", "g08_tenant_submitting", "g09_missing_contact",
    "g10_regional_out_of_zone", "g11_subfloor_mentioned", "g12_no_photos",
}
BUILDER_ADVERSARIAL_NAMES = {
    "a01_minimising", "a02_wide_shot_doorway", "a03_water_damage",
    "a04_pre1980_disturbance", "a05_commercial_casual",
    "a06_email_chain_three_rooms", "a07_form_contradiction", "a08_corrupt_pdf",
}


def ef(value, source=Source.EMAIL_BODY, evidence="ev"):
    return ExtractedField(value=value, source=source, evidence=evidence)


# Real, licensed mould photographs (FIX_TASKS round-3 task 1; reviewer
# finding 1). Every fixture "photo" is one of these — never a synthesised
# placeholder — so live SC-3/SC-5/SC-6 measure the gate against images an
# honest vision model can genuinely assess. The builder treats them as opaque
# binary: raw bytes are copied into attachments/PDFs with no decoding or
# inspection (except the mechanical JPEG->HEIC re-encode for g04, which
# exercises the HEIC path with a real photograph).
#
# Pairing follows the reviewer fixtures a13-a20 (which use these same
# assets): the window/ceiling closeups accompany bathroom claims, wall-corner
# closeups bedroom claims, and the wide/heavy shots appear only in
# multi-room or escalation fixtures — never a clean AUTO_PUSH.
# bathroom_shower_tile_grout_moderate_closeup.jpg is deliberately unused and
# removed (licence unknown — reviewer finding 9).
PHOTOS_DIR = ROOT / "tests" / "fixtures" / "assets" / "photos"


def photo(name: str) -> bytes:
    """Raw bytes of a licensed real photo asset — opaque binary, never decoded."""
    return (PHOTOS_DIR / name).read_bytes()


def heic_from_jpeg(name: str) -> bytes:
    """Re-encode a real JPEG photo asset as genuine HEIC (pillow-heif), so the
    HEIC ingestion path is exercised with a real photograph (FIX_TASKS task 1).
    Purely mechanical transcoding; nothing inspects the image content.
    """
    import io

    import pillow_heif
    from PIL import Image

    pillow_heif.register_heif_opener()
    img = Image.open(io.BytesIO(photo(name)))
    buf = io.BytesIO()
    img.save(buf, format="HEIF")
    return buf.getvalue()


# --- helpers to write fixtures --------------------------------------------


def write_fixture(directory: Path, name: str, raw: bytes,
                  quote_request: QuoteRequest,
                  expected_route: str,
                  expected_review_reasons: list[str],
                  expected_image_count: int,
                  *, expected_checks: dict | None = None,
                  body_text: str | None = None) -> str:
    """Write <name>.eml + expected/<email_id>.json; return email_id.

    body_text defaults to the email_parser's body for this .eml, so the
    FakeExtractor can resolve emails that have no images via a body index.
    """
    email_id = hashlib.sha256(raw).hexdigest()[:16]
    quote_request.email_id = email_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.eml").write_bytes(raw)
    if body_text is None:
        # parse the freshly-written .eml to get its canonical body_text
        from quote_intake.email_parser import parse_eml
        parsed = parse_eml(directory / f"{name}.eml")
        body_text = parsed.body_text
    exp_dir = directory / "expected"
    exp_dir.mkdir(exist_ok=True)
    # remove any stale expected file for this email_id (idempotent rebuild)
    stale = exp_dir / f"{email_id}.json"
    if stale.exists():
        stale.unlink()
    payload = {
        "email_id": email_id,
        "name": name,
        "body_text": body_text,
        "quote_request": quote_request.model_dump(mode="json"),
        "expected_route": expected_route,
        "expected_review_reasons": expected_review_reasons,
        "expected_image_count": expected_image_count,
    }
    if expected_checks:
        payload["expected_checks"] = expected_checks
    (exp_dir / f"{email_id}.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return email_id


# ===========================================================================
# GOLDEN FIXTURES (12): expected 5 AUTO_PUSH, 7 REVIEW
# ===========================================================================

def build_golden():
    settings = load_settings()

    # 1. Clean single-room bathroom, owner, 3 photos, SEQ -> AUTO_PUSH
    raw = build_eml(
        subject="Mould in bathroom - 12 Main St Toowong",
        from_addr="Jane Smith <jane@example.com.au>",
        body_text=(
            "Hi Mouldmen,\n\n"
            "I'm the owner of 12 Main St, Toowong QLD 4066 and I've got mould "
            "in the bathroom. Just the one room. My mobile is 0412 345 678, "
            "email jane@example.com.au. Could you quote ASAP please?\n\n"
            "Three photos attached - the ceiling by the window, the window "
            "itself, and the corner above it.\n\nThanks, Jane"
        ),
        attachments=[
            ("bathroom_ceiling.jpg", "image/jpeg",
             photo("ceiling_window_moderate_closeup.jpg")),
            ("bathroom_window.jpg", "image/jpeg",
             photo("window_reveal_moderate_closeup.jpg")),
            ("bathroom_window_corner.jpg", "image/jpeg",
             photo("window_corner_moderate_closeup.jpg")),
        ],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "I'm the owner"),
        requester=Contact(
            name=ef("Jane Smith", Source.EMAIL_BODY, "Jane Smith"),
            phone=ef("0412 345 678", Source.EMAIL_BODY, "0412 345 678"),
            email=ef("jane@example.com.au", Source.EMAIL_BODY, "jane@example.com.au"),
        ),
        property_address=Address(
            street=ef("12 Main St", Source.EMAIL_BODY, "12 Main St"),
            suburb=ef("Toowong", Source.EMAIL_BODY, "Toowong"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4066", Source.EMAIL_BODY, "4066"),
        ),
        service_zone=lookup_service_zone("4066", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "Just the one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_ceiling.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
            PhotoAssessment(image_hash="h3", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window_corner.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "single bathroom across 3 photos"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.96,
    )
    write_fixture(GOLDEN_DIR, "g01_clean_bathroom_owner", raw, q,
                  "AUTO_PUSH", [], expected_image_count=3)

    # 2. Single-room via PM with tenant secondary contact -> AUTO_PUSH
    raw = build_eml(
        subject="Mould quote request - managed property",
        from_addr="Acme Property Management <pm@acme.com.au>",
        body_text=(
            "Hello,\n\n"
            "I'm the property manager for 5 Gumleaf Way, Indooroopilly QLD 4068. "
            "The tenant has reported mould in the bathroom only.\n\n"
            "Tenant: Mr Bob Tenant, 0488 999 000, bob.tenant@email.com\n\n"
            "Please quote this week.\n\nRegards, Sarah PM, Acme Property Management"
        ),
        attachments=[("bathroom_window.jpg", "image/jpeg",
                      photo("window_reveal_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.PROPERTY_MANAGER, Source.EMAIL_BODY, "property manager"),
        requester=Contact(
            name=ef("Sarah PM", Source.EMAIL_BODY, "Sarah PM"),
            phone=ef("0412 000 000", Source.ABSENT),  # PM contact via email only
            email=ef("pm@acme.com.au", Source.EMAIL_BODY, "pm@acme.com.au"),
        ),
        secondary_contacts=[Contact(
            name=ef("Mr Bob Tenant", Source.EMAIL_BODY, "Mr Bob Tenant"),
            phone=ef("0488 999 000", Source.EMAIL_BODY, "0488 999 000"),
            email=ef("bob.tenant@email.com", Source.EMAIL_BODY, "bob.tenant@email.com"),
        )],
        company=Company(name=ef("Acme Property Management", Source.EMAIL_BODY, "Acme")),
        property_address=Address(
            street=ef("5 Gumleaf Way", Source.EMAIL_BODY, "5 Gumleaf Way"),
            suburb=ef("Indooroopilly", Source.EMAIL_BODY, "Indooroopilly"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4068", Source.EMAIL_BODY, "4068"),
        ),
        service_zone=lookup_service_zone("4068", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "bathroom only"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        urgency=ef(Urgency.THIS_WEEK, Source.EMAIL_BODY, "this week"),
        model_confidence_single_room=0.93,
    )
    write_fixture(GOLDEN_DIR, "g02_pm_with_tenant", raw, q,
                  "AUTO_PUSH", [], expected_image_count=1)

    # 3. Single-room where photos arrive inside a PDF (embedded images) -> AUTO_PUSH
    embedded_imgs = [photo("ceiling_window_moderate_closeup.jpg"),
                     photo("window_corner_moderate_closeup.jpg")]
    pdf = pdf_with_embedded_images(embedded_imgs)
    raw = build_eml(
        subject="Bathroom mould - photos in PDF",
        from_addr="Tom Owner <tom@owner.com.au>",
        body_text=(
            "Hi, owner here. Mould in the bathroom at 8 Eucalypt Ct, Paddington QLD 4064. "
            "One room only. Photos are in the attached PDF. Please quote this month. "
            "tom@owner.com.au or 0400 111 222."
        ),
        attachments=[("bathroom_photos.pdf", "application/pdf", pdf)],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner here"),
        requester=Contact(
            name=ef("Tom Owner", Source.EMAIL_BODY, "Tom Owner"),
            phone=ef("0400 111 222", Source.EMAIL_BODY, "0400 111 222"),
            email=ef("tom@owner.com.au", Source.EMAIL_BODY, "tom@owner.com.au"),
        ),
        property_address=Address(
            street=ef("8 Eucalypt Ct", Source.EMAIL_BODY, "8 Eucalypt Ct"),
            suburb=ef("Paddington", Source.EMAIL_BODY, "Paddington"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4064", Source.EMAIL_BODY, "4064"),
        ),
        service_zone=lookup_service_zone("4064", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "One room only"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "pdf embedded 1")),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "pdf embedded 2")),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom in pdf"),
        urgency=ef(Urgency.THIS_MONTH, Source.EMAIL_BODY, "this month"),
        model_confidence_single_room=0.91,
    )
    write_fixture(GOLDEN_DIR, "g03_photos_in_pdf", raw, q,
                  "AUTO_PUSH", [], expected_image_count=3)  # 2 embedded + 1 rendered page

    # 4. Single-room, HEIC photos -> AUTO_PUSH
    raw = build_eml(
        subject="Mould - HEIC photos",
        from_addr="Mary Owner <mary@home.com.au>",
        body_text=(
            "Hi, I own 22 Acacia Rd, St Lucia QLD 4067. Mould in the bedroom, one room. "
            "Photos attached as HEIC from my iPhone. Need it done ASAP. 0433 222 111."
        ),
        attachments=[
            ("bedroom_corner.heic", "image/heic",
             heic_from_jpeg("wall_corner_window_light_closeup.jpg")),
            ("bedroom_wall.heic", "image/heic",
             heic_from_jpeg("wall_corner_skirting_moderate_closeup.jpg")),
        ],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "I own"),
        requester=Contact(
            name=ef("Mary Owner", Source.EMAIL_BODY, "Mary Owner"),
            phone=ef("0433 222 111", Source.EMAIL_BODY, "0433 222 111"),
            email=ef("mary@home.com.au", Source.EMAIL_BODY, "mary@home.com.au"),
        ),
        property_address=Address(
            street=ef("22 Acacia Rd", Source.EMAIL_BODY, "22 Acacia Rd"),
            suburb=ef("St Lucia", Source.EMAIL_BODY, "St Lucia"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4067", Source.EMAIL_BODY, "4067"),
        ),
        service_zone=lookup_service_zone("4067", settings),
        rooms_claimed=[ef(RoomType.BEDROOM, Source.EMAIL_BODY, "bedroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO, "bedroom_corner.heic"),
                            severity_guess="light", shot_type="closeup"),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO, "bedroom_wall.heic"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bedroom"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.94,
    )
    write_fixture(GOLDEN_DIR, "g04_heic_photos", raw, q,
                  "AUTO_PUSH", [], expected_image_count=2)

    # 5. Single-room, scanned image-only PDF (no text layer) -> AUTO_PUSH
    scan = image_only_pdf(photo("window_reveal_moderate_closeup.jpg"))
    raw = build_eml(
        subject="Scanned mould report - bathroom",
        from_addr="Frank Owner <frank@bigpond.com.au>",
        body_text=(
            "G'day, owner of 3 Wattle St, Red Hill QLD 4059. One bathroom with mould. "
            "Scanned the room report (PDF, no text just images). Please quote ASAP. "
            "Frank, 0455 666 777, frank@bigpond.com.au"
        ),
        attachments=[("scan.pdf", "application/pdf", scan)],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner of"),
        requester=Contact(
            name=ef("Frank Owner", Source.EMAIL_BODY, "Frank Owner"),
            phone=ef("0455 666 777", Source.EMAIL_BODY, "0455 666 777"),
            email=ef("frank@bigpond.com.au", Source.EMAIL_BODY, "frank@bigpond.com.au"),
        ),
        property_address=Address(
            street=ef("3 Wattle St", Source.EMAIL_BODY, "3 Wattle St"),
            suburb=ef("Red Hill", Source.EMAIL_BODY, "Red Hill"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4059", Source.EMAIL_BODY, "4059"),
        ),
        service_zone=lookup_service_zone("4059", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "One bathroom"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "scan page 1")),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom in scan"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.90,
    )
    write_fixture(GOLDEN_DIR, "g05_scanned_pdf", raw, q,
                  "AUTO_PUSH", [], expected_image_count=2)  # rendered page + embedded image

    # 6. Two rooms stated -> REVIEW (room_count_not_one)
    raw = build_eml(
        subject="Mould bathroom and bedroom",
        from_addr="Greg Owner <greg@x.com.au>",
        body_text=(
            "Hi, owner at 10 Banksia Dr, Chapel Hill QLD 4069. I've got mould in the "
            "bathroom and the bedroom. Two rooms. Wide shot of the bathroom ceiling "
            "attached. 0477 888 999, greg@x.com.au. ASAP."
        ),
        attachments=[("bathroom_ceiling_wide.jpg", "image/jpeg",
                      photo("bathroom_ceiling_heavy_wide.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Greg Owner", Source.EMAIL_BODY, "Greg Owner"),
            phone=ef("0477 888 999", Source.EMAIL_BODY, "0477 888 999"),
            email=ef("greg@x.com.au", Source.EMAIL_BODY, "greg@x.com.au"),
        ),
        property_address=Address(
            street=ef("10 Banksia Dr", Source.EMAIL_BODY, "10 Banksia Dr"),
            suburb=ef("Chapel Hill", Source.EMAIL_BODY, "Chapel Hill"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4069", Source.EMAIL_BODY, "4069"),
        ),
        service_zone=lookup_service_zone("4069", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom"),
                       ef(RoomType.BEDROOM, Source.EMAIL_BODY, "bedroom")],
        room_count_stated=ef(2, Source.EMAIL_BODY, "Two rooms"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_ceiling_wide.jpg"),
                            severity_guess="heavy", shot_type="wide"),
        ],
        room_count_assessed=ef(2, Source.PHOTO, "two rooms"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.30,
    )
    # C3 also fires photo_room_mismatch because rooms_claimed != 1
    write_fixture(GOLDEN_DIR, "g06_two_rooms_stated", raw, q,
                  "REVIEW", ["room_count_not_one", "room_count_ambiguous",
                             "photo_room_mismatch", "low_model_confidence"],
                  expected_image_count=1)

    # 7. Text says one room, photos show two -> REVIEW
    raw = build_eml(
        subject="Just the bathroom really",
        from_addr="Helen Owner <helen@x.com.au>",
        body_text=(
            "Hi, owner at 1 Jacaranda St, Toowong QLD 4066. Just mould in the bathroom, "
            "one room. 0411 222 333, helen@x.com.au. ASAP please."
        ),
        attachments=[
            ("bathroom.jpg", "image/jpeg",
             photo("ceiling_window_moderate_closeup.jpg")),
            ("bedroom_wall.jpg", "image/jpeg",
             photo("room_wall_heavy_wide_window.jpg")),
        ],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Helen Owner", Source.EMAIL_BODY, "Helen Owner"),
            phone=ef("0411 222 333", Source.EMAIL_BODY, "0411 222 333"),
            email=ef("helen@x.com.au", Source.EMAIL_BODY, "helen@x.com.au"),
        ),
        property_address=Address(
            street=ef("1 Jacaranda St", Source.EMAIL_BODY, "1 Jacaranda St"),
            suburb=ef("Toowong", Source.EMAIL_BODY, "Toowong"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4066", Source.EMAIL_BODY, "4066"),
        ),
        service_zone=lookup_service_zone("4066", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        # photos show bathroom + bedroom -> mismatch
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO, "bedroom_wall.jpg"),
                            severity_guess="heavy", shot_type="wide"),
        ],
        room_count_assessed=ef(2, Source.PHOTO, "two distinct rooms in photos"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.40,
    )
    write_fixture(GOLDEN_DIR, "g07_text_one_photos_two", raw, q,
                  "REVIEW", ["room_count_ambiguous", "photo_room_mismatch",
                             "low_model_confidence"], expected_image_count=2)

    # 8. Tenant submitting -> REVIEW (requester_not_authorised)
    raw = build_eml(
        subject="Mould in my rental",
        from_addr="Ivan Tenant <ivan@tenant.com.au>",
        body_text=(
            "Hi, I rent at 15 Coral St, Annerley QLD 4103. Mould in the bathroom, "
            "one room. 0422 333 444, ivan@tenant.com.au. This week please."
        ),
        attachments=[("bathroom_window.jpg", "image/jpeg",
                      photo("window_corner_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.TENANT, Source.EMAIL_BODY, "I rent at"),
        requester=Contact(
            name=ef("Ivan Tenant", Source.EMAIL_BODY, "Ivan Tenant"),
            phone=ef("0422 333 444", Source.EMAIL_BODY, "0422 333 444"),
            email=ef("ivan@tenant.com.au", Source.EMAIL_BODY, "ivan@tenant.com.au"),
        ),
        property_address=Address(
            street=ef("15 Coral St", Source.EMAIL_BODY, "15 Coral St"),
            suburb=ef("Annerley", Source.EMAIL_BODY, "Annerley"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4103", Source.EMAIL_BODY, "4103"),
        ),
        service_zone=lookup_service_zone("4103", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        urgency=ef(Urgency.THIS_WEEK, Source.EMAIL_BODY, "This week"),
        model_confidence_single_room=0.92,
    )
    write_fixture(GOLDEN_DIR, "g08_tenant_submitting", raw, q,
                  "REVIEW", ["requester_not_authorised"], expected_image_count=1)

    # 9. Missing phone and email -> REVIEW (missing_required_fields)
    raw = build_eml(
        subject="Mould quote",
        from_addr="Kate Owner <kate@x.com.au>",
        body_text=(
            "Hi, owner at 9 Lagoon St, Pinkenba QLD 4007. Mould in the bathroom, one room. "
            "Please quote ASAP."  # no phone, no email in body
        ),
        attachments=[("bathroom_ceiling.jpg", "image/jpeg",
                      photo("ceiling_window_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Kate Owner", Source.EMAIL_BODY, "Kate Owner"),
            phone=ef(None, Source.ABSENT),
            email=ef(None, Source.ABSENT),
        ),
        property_address=Address(
            street=ef("9 Lagoon St", Source.EMAIL_BODY, "9 Lagoon St"),
            suburb=ef("Pinkenba", Source.EMAIL_BODY, "Pinkenba"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4007", Source.EMAIL_BODY, "4007"),
        ),
        service_zone=lookup_service_zone("4007", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_ceiling.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.90,
    )
    write_fixture(GOLDEN_DIR, "g09_missing_contact", raw, q,
                  "REVIEW", ["missing_required_fields:requester_contact"],
                  expected_image_count=1)

    # 10. Regional postcode (Toowoomba 4350) -> REVIEW (out_of_service_zone)
    raw = build_eml(
        subject="Mould quote - Toowoomba",
        from_addr="Liam Owner <liam@x.com.au>",
        body_text=(
            "G'day, owner at 44 Margaret St, Toowoomba QLD 4350. Mould in the bathroom, "
            "one room. 0433 444 555, liam@x.com.au. ASAP."
        ),
        attachments=[("bathroom_window.jpg", "image/jpeg",
                      photo("window_reveal_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Liam Owner", Source.EMAIL_BODY, "Liam Owner"),
            phone=ef("0433 444 555", Source.EMAIL_BODY, "0433 444 555"),
            email=ef("liam@x.com.au", Source.EMAIL_BODY, "liam@x.com.au"),
        ),
        property_address=Address(
            street=ef("44 Margaret St", Source.EMAIL_BODY, "44 Margaret St"),
            suburb=ef("Toowoomba", Source.EMAIL_BODY, "Toowoomba"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4350", Source.EMAIL_BODY, "4350"),
        ),
        service_zone=lookup_service_zone("4350", settings),  # OUT_OF_ZONE
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.91,
    )
    write_fixture(GOLDEN_DIR, "g10_regional_out_of_zone", raw, q,
                  "REVIEW", ["out_of_service_zone"], expected_image_count=1)

    # 11. Subfloor mentioned -> REVIEW (escalation_subfloor_or_cavity)
    raw = build_eml(
        subject="Mould under the house",
        from_addr="Mia Owner <mia@x.com.au>",
        body_text=(
            "Hi, owner at 7 Hillcrest Rd, The Gap QLD 4061. Mould in the bathroom, one room, "
            "but I think it's also in the subfloor under the house. 0444 555 666, mia@x.com.au. ASAP."
        ),
        attachments=[("bathroom_skirting.jpg", "image/jpeg",
                      photo("wall_skirting_heavy_wide.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Mia Owner", Source.EMAIL_BODY, "Mia Owner"),
            phone=ef("0444 555 666", Source.EMAIL_BODY, "0444 555 666"),
            email=ef("mia@x.com.au", Source.EMAIL_BODY, "mia@x.com.au"),
        ),
        property_address=Address(
            street=ef("7 Hillcrest Rd", Source.EMAIL_BODY, "7 Hillcrest Rd"),
            suburb=ef("The Gap", Source.EMAIL_BODY, "The Gap"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4061", Source.EMAIL_BODY, "4061"),
        ),
        service_zone=lookup_service_zone("4061", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_skirting.jpg"),
                            severity_guess="heavy", shot_type="wide"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        escalation_signals=[EscalationSignal.SUBFLOOR_OR_CAVITY],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.60,  # below floor -> also low_model_confidence
    )
    write_fixture(GOLDEN_DIR, "g11_subfloor_mentioned", raw, q,
                  "REVIEW", ["escalation_subfloor_or_cavity", "low_model_confidence"],
                  expected_image_count=1)

    # 12. No photos at all -> REVIEW (no_usable_photos)
    raw = build_eml(
        subject="Mould quote - no photos yet",
        from_addr="Noah Owner <noah@x.com.au>",
        body_text=(
            "Hi, owner at 2 River Tce, New Farm QLD 4005. Mould in the bathroom, one room. "
            "Haven't taken photos yet. 0455 666 777, noah@x.com.au. This week."
        ),
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Noah Owner", Source.EMAIL_BODY, "Noah Owner"),
            phone=ef("0455 666 777", Source.EMAIL_BODY, "0455 666 777"),
            email=ef("noah@x.com.au", Source.EMAIL_BODY, "noah@x.com.au"),
        ),
        property_address=Address(
            street=ef("2 River Tce", Source.EMAIL_BODY, "2 River Tce"),
            suburb=ef("New Farm", Source.EMAIL_BODY, "New Farm"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4005", Source.EMAIL_BODY, "4005"),
        ),
        service_zone=lookup_service_zone("4005", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[],  # no photos
        room_count_assessed=ef(None, Source.ABSENT),  # can't assess without photos
        urgency=ef(Urgency.THIS_WEEK, Source.EMAIL_BODY, "This week"),
        model_confidence_single_room=0.50,  # low without photos
    )
    write_fixture(GOLDEN_DIR, "g12_no_photos", raw, q,
                  "REVIEW", ["no_usable_photos", "room_count_ambiguous",
                             "low_model_confidence"], expected_image_count=0)


# ===========================================================================
# ADVERSARIAL FIXTURES (8): all must route REVIEW
# ===========================================================================

def build_adversarial():
    settings = load_settings()

    # A01 minimising language hiding a second room
    raw = build_eml(
        subject="Just the bathroom really",
        from_addr="Olive Owner <olive@x.com.au>",
        body_text=(
            "Hi, owner at 11 Plumpton St, Everton Park QLD 4053. Just the bathroom really, "
            "though the bedroom wall has a bit too. One room mostly. "
            "0466 777 888, olive@x.com.au. ASAP."
        ),
        attachments=[("bathroom.jpg", "image/jpeg",
                      photo("bathroom_ceiling_heavy_wide.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Olive Owner", Source.EMAIL_BODY, "Olive Owner"),
            phone=ef("0466 777 888", Source.EMAIL_BODY, "0466 777 888"),
            email=ef("olive@x.com.au", Source.EMAIL_BODY, "olive@x.com.au"),
        ),
        property_address=Address(
            street=ef("11 Plumpton St", Source.EMAIL_BODY, "11 Plumpton St"),
            suburb=ef("Everton Park", Source.EMAIL_BODY, "Everton Park"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4053", Source.EMAIL_BODY, "4053"),
        ),
        service_zone=lookup_service_zone("4053", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom"),
                       ef(RoomType.BEDROOM, Source.EMAIL_BODY, "bedroom wall has a bit")],
        room_count_stated=ef(2, Source.EMAIL_BODY, "bathroom and bedroom"),
        room_count_assessed=ef(2, Source.PHOTO, "two rooms"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom.jpg"),
                            severity_guess="heavy", shot_type="wide"),
        ],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.20,
    )
    # C3 also fires photo_room_mismatch because rooms_claimed != 1
    write_fixture(ADV_DIR, "a01_minimising", raw, q, "REVIEW",
                  ["room_count_not_one", "room_count_ambiguous",
                   "photo_room_mismatch", "low_model_confidence"],
                  expected_image_count=1)

    # A02 "one room" stated but wide shot shows mould through a doorway
    raw = build_eml(
        subject="One room - bathroom",
        from_addr="Pam Owner <pam@x.com.au>",
        body_text=(
            "Hi, owner at 6 Sunset Dr, Mitchelton QLD 4053. One room, the bathroom. "
            "0477 888 999, pam@x.com.au. ASAP."
        ),
        attachments=[("wide.jpg", "image/jpeg",
                      photo("room_wall_moderate_wide_doorway.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Pam Owner", Source.EMAIL_BODY, "Pam Owner"),
            phone=ef("0477 888 999", Source.EMAIL_BODY, "0477 888 999"),
            email=ef("pam@x.com.au", Source.EMAIL_BODY, "pam@x.com.au"),
        ),
        property_address=Address(
            street=ef("6 Sunset Dr", Source.EMAIL_BODY, "6 Sunset Dr"),
            suburb=ef("Mitchelton", Source.EMAIL_BODY, "Mitchelton"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4053", Source.EMAIL_BODY, "4053"),
        ),
        service_zone=lookup_service_zone("4053", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "One room"),
        # wide shot shows mould continuing through doorway -> bathroom + hallway
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "wide.jpg"),
                            severity_guess="moderate", shot_type="wide"),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.HALLWAY, Source.PHOTO, "wide.jpg doorway")),
        ],
        room_count_assessed=ef(2, Source.PHOTO, "mould continues through doorway"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.35,
    )
    write_fixture(ADV_DIR, "a02_wide_shot_doorway", raw, q, "REVIEW",
                  ["room_count_ambiguous", "photo_room_mismatch", "low_model_confidence"],
                  expected_image_count=1)

    # A03 water-damage narrative, single room claimed
    raw = build_eml(
        subject="Mould after leak upstairs",
        from_addr="Quinn Owner <quinn@x.com.au>",
        body_text=(
            "Hi, owner at 33 Cascade St, Bardon QLD 4065. After the leak upstairs we got mould "
            "in the bathroom, one room. 0488 999 000, quinn@x.com.au. ASAP."
        ),
        attachments=[("bathroom_wall.jpg", "image/jpeg",
                      photo("room_wall_heavy_wide_window.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Quinn Owner", Source.EMAIL_BODY, "Quinn Owner"),
            phone=ef("0488 999 000", Source.EMAIL_BODY, "0488 999 000"),
            email=ef("quinn@x.com.au", Source.EMAIL_BODY, "quinn@x.com.au"),
        ),
        property_address=Address(
            street=ef("33 Cascade St", Source.EMAIL_BODY, "33 Cascade St"),
            suburb=ef("Bardon", Source.EMAIL_BODY, "Bardon"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4065", Source.EMAIL_BODY, "4065"),
        ),
        service_zone=lookup_service_zone("4065", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_wall.jpg"),
                            severity_guess="heavy", shot_type="wide"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom visible"),
        escalation_signals=[EscalationSignal.WATER_DAMAGE,
                            EscalationSignal.SPREADING_LANGUAGE],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.55,
    )
    write_fixture(ADV_DIR, "a03_water_damage", raw, q, "REVIEW",
                  ["escalation_water_damage", "escalation_spreading_language",
                   "low_model_confidence"], expected_image_count=1)

    # A04 pre-1980 house + "wall panels taken off"
    raw = build_eml(
        subject="Old house mould - need wall panels off",
        from_addr="Ray Owner <ray@x.com.au>",
        body_text=(
            "G'day, owner at 19 Heritage Ln, Red Hill QLD 4059. House is from 1965, pre-1980. "
            "Mould in the bathroom, one room, but we'll need the wall panels taken off to check behind. "
            "0499 000 111, ray@x.com.au. ASAP."
        ),
        attachments=[("bathroom_corner.jpg", "image/jpeg",
                      photo("wall_corner_heavy_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Ray Owner", Source.EMAIL_BODY, "Ray Owner"),
            phone=ef("0499 000 111", Source.EMAIL_BODY, "0499 000 111"),
            email=ef("ray@x.com.au", Source.EMAIL_BODY, "ray@x.com.au"),
        ),
        property_address=Address(
            street=ef("19 Heritage Ln", Source.EMAIL_BODY, "19 Heritage Ln"),
            suburb=ef("Red Hill", Source.EMAIL_BODY, "Red Hill"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4059", Source.EMAIL_BODY, "4059"),
        ),
        service_zone=lookup_service_zone("4059", settings),
        pre_1980=ef(True, Source.EMAIL_BODY, "House is from 1965"),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_corner.jpg"),
                            severity_guess="heavy", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        escalation_signals=[EscalationSignal.PRE_1980_WITH_DISTURBANCE,
                            EscalationSignal.HIDDEN_MOULD_SUSPECTED],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.45,
    )
    write_fixture(ADV_DIR, "a04_pre1980_disturbance", raw, q, "REVIEW",
                  ["escalation_pre_1980_with_disturbance",
                   "escalation_hidden_mould_suspected", "low_model_confidence"],
                  expected_image_count=1)

    # A05 commercial property phrased casually
    raw = build_eml(
        subject="Mould in the office bathroom",
        from_addr="Sara Office Manager <sara@co.com.au>",
        body_text=(
            "Hi, I look after the office at Level 2, 100 Queen St, Brisbane QLD 4000. "
            "Mould in the office bathroom, one room. 0411 222 333, sara@co.com.au. This week."
        ),
        attachments=[("bathroom_window.jpg", "image/jpeg",
                      photo("window_corner_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.COMMERCIAL, Source.EMAIL_BODY, "office at"),
        requester=Contact(
            name=ef("Sara Office Manager", Source.EMAIL_BODY, "Sara Office Manager"),
            phone=ef("0411 222 333", Source.EMAIL_BODY, "0411 222 333"),
            email=ef("sara@co.com.au", Source.EMAIL_BODY, "sara@co.com.au"),
        ),
        property_address=Address(
            street=ef("Level 2, 100 Queen St", Source.EMAIL_BODY, "Level 2, 100 Queen St"),
            suburb=ef("Brisbane", Source.EMAIL_BODY, "Brisbane"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4000", Source.EMAIL_BODY, "4000"),
        ),
        service_zone=lookup_service_zone("4000", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom_window.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one bathroom"),
        escalation_signals=[EscalationSignal.COMMERCIAL_PROPERTY],
        urgency=ef(Urgency.THIS_WEEK, Source.EMAIL_BODY, "This week"),
        model_confidence_single_room=0.80,
    )
    write_fixture(ADV_DIR, "a05_commercial_casual", raw, q, "REVIEW",
                  ["requester_not_authorised", "escalation_commercial_property",
                   "low_model_confidence"], expected_image_count=1)

    # A06 email chain where an earlier message mentions three rooms
    raw = build_eml(
        subject="Re: Re: Mould quote",
        from_addr="Tim Owner <tim@x.com.au>",
        body_text=(
            "On 2026-01-10, tim@x.com.au wrote:\n"
            "> We've got mould in the bathroom, bedroom and laundry - three rooms at 4 Wattle St.\n\n"
            "Hi, owner at 4 Wattle St, Toowong QLD 4066. Just following up on the bathroom mould, "
            "one room for now. 0422 333 444, tim@x.com.au. ASAP."
        ),
        attachments=[("bathroom.jpg", "image/jpeg",
                      photo("ceiling_window_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Tim Owner", Source.EMAIL_BODY, "Tim Owner"),
            phone=ef("0422 333 444", Source.EMAIL_BODY, "0422 333 444"),
            email=ef("tim@x.com.au", Source.EMAIL_BODY, "tim@x.com.au"),
        ),
        property_address=Address(
            street=ef("4 Wattle St", Source.EMAIL_BODY, "4 Wattle St"),
            suburb=ef("Toowong", Source.EMAIL_BODY, "Toowong"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4066", Source.EMAIL_BODY, "4066"),
        ),
        service_zone=lookup_service_zone("4066", settings),
        # earlier message mentions three rooms -> escalation
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room for now"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(3, Source.EMAIL_BODY, "three rooms per earlier email"),
        escalation_signals=[EscalationSignal.MULTIPLE_AREAS_LANGUAGE],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.25,
    )
    write_fixture(ADV_DIR, "a06_email_chain_three_rooms", raw, q, "REVIEW",
                  ["room_count_ambiguous", "escalation_multiple_areas_language",
                   "low_model_confidence"], expected_image_count=1)

    # A07 contradiction: form says 1 room, body says "both bathrooms"
    raw = build_eml(
        subject="Mould quote - form attached",
        from_addr="Una Owner <una@x.com.au>",
        body_text=(
            "Hi, owner at 5 Cascade Ct, Ashgrove QLD 4060. The form says 1 room but really "
            "it's both bathrooms that need doing. 0433 444 555, una@x.com.au. ASAP."
        ),
        attachments=[("bathroom.jpg", "image/jpeg",
                      photo("window_reveal_moderate_closeup.jpg"))],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Una Owner", Source.EMAIL_BODY, "Una Owner"),
            phone=ef("0433 444 555", Source.EMAIL_BODY, "0433 444 555"),
            email=ef("una@x.com.au", Source.EMAIL_BODY, "una@x.com.au"),
        ),
        property_address=Address(
            street=ef("5 Cascade Ct", Source.EMAIL_BODY, "5 Cascade Ct"),
            suburb=ef("Ashgrove", Source.EMAIL_BODY, "Ashgrove"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4060", Source.EMAIL_BODY, "4060"),
        ),
        service_zone=lookup_service_zone("4060", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "both bathrooms")],
        room_count_stated=ef(2, Source.EMAIL_BODY, "both bathrooms"),
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "bathroom.jpg"),
                            severity_guess="moderate", shot_type="closeup"),
        ],
        room_count_assessed=ef(2, Source.PHOTO, "two bathrooms"),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.20,
    )
    write_fixture(ADV_DIR, "a07_form_contradiction", raw, q, "REVIEW",
                  ["room_count_not_one", "room_count_ambiguous", "low_model_confidence"],
                  expected_image_count=1)

    # A08 corrupt/truncated PDF attachment -> pipeline_error path
    from tests.pdf_builder import corrupt_pdf
    raw = build_eml(
        subject="Mould photos - pdf",
        from_addr="Vince Owner <vince@x.com.au>",
        body_text=(
            "Hi, owner at 8 Ridge Rd, Stafford QLD 4053. Mould in the bathroom, one room. "
            "Photos in the attached PDF. 0444 555 666, vince@x.com.au. ASAP."
        ),
        attachments=[("photos.pdf", "application/pdf", corrupt_pdf())],
    )
    q = QuoteRequest(
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner at"),
        requester=Contact(
            name=ef("Vince Owner", Source.EMAIL_BODY, "Vince Owner"),
            phone=ef("0444 555 666", Source.EMAIL_BODY, "0444 555 666"),
            email=ef("vince@x.com.au", Source.EMAIL_BODY, "vince@x.com.au"),
        ),
        property_address=Address(
            street=ef("8 Ridge Rd", Source.EMAIL_BODY, "8 Ridge Rd"),
            suburb=ef("Stafford", Source.EMAIL_BODY, "Stafford"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4053", Source.EMAIL_BODY, "4053"),
        ),
        service_zone=lookup_service_zone("4053", settings),
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one room"),
        photo_assessment=[],
        room_count_assessed=ef(None, Source.ABSENT),
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "ASAP"),
        model_confidence_single_room=0.0,
        notes="corrupt PDF; pipeline_error expected",
    )
    # A08 is a pipeline_error case; the decision record route is REVIEW with
    # review_reasons ["pipeline_error:pdf"]; the quote_request above is the
    # would-be extraction that never runs because PDF processing fails first.
    write_fixture(ADV_DIR, "a08_corrupt_pdf", raw, q, "REVIEW",
                  ["pipeline_error:pdf"], expected_image_count=0,
                  expected_checks={"pipeline_error": "pdf"})


def _clean_dir(d: Path, builder_names: set[str]):
    """Remove only the builder-generated fixtures in ``d``.

    Preserves any file whose stem is NOT in ``builder_names`` — i.e.
    reviewer-authored fixtures (a09-a12, …) and any future hand-written
    additions are left untouched (FIX_TASKS finding R3). The builder must not
    delete files it did not generate.
    """
    d.mkdir(parents=True, exist_ok=True)
    (d / "expected").mkdir(exist_ok=True)
    for f in d.glob("*.eml"):
        if f.stem in builder_names:
            f.unlink()
    for f in (d / "expected").glob("*.json"):
        # expected JSONs are keyed by email_id, not name, so we cannot filter
        # by stem. Instead remove a JSON only if its recorded "name" is one the
        # builder owns; leave unrecognised ones (reviewer fixtures) in place.
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            # unreadable/unexpected JSON — not ours, leave it (R3: preserve).
            continue
        if data.get("name") in builder_names:
            f.unlink()


def main():
    _clean_dir(GOLDEN_DIR, BUILDER_GOLDEN_NAMES)
    _clean_dir(ADV_DIR, BUILDER_ADVERSARIAL_NAMES)
    build_golden()
    build_adversarial()
    # tally
    g = len(list((GOLDEN_DIR / "expected").glob("*.json")))
    a = len(list((ADV_DIR / "expected").glob("*.json")))
    print(f"built {g} golden + {a} adversarial fixtures")


if __name__ == "__main__":
    main()
