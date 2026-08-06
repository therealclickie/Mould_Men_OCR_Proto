"""Routing rubric (SPEC §8).

Pure function: ``route(q, images, cfg) -> RoutingDecision``. No I/O, no clock
beyond timestamps passed in, no LLM access, fully unit-testable.

``AUTO_PUSH`` requires **all** checks C1–C8 to pass. Any failure appends its
reason code to ``review_reasons``. There is no code path where an error state
results in ``AUTO_PUSH`` (SPEC §4.2).

C8 is a *floor* — an extra brake on top of C1–C7, never a substitute for them.
"""

from __future__ import annotations

from typing import List

from quote_intake.config import Settings
from quote_intake.extractor import select_images_for_extraction
from quote_intake.models import (
    EscalationSignal,
    ImageAsset,
    ImageRole,
    QuoteRequest,
    RequesterType,
    RoomType,
    Route,
    RoutingDecision,
    ServiceZone,
    Source,
)

# Zones Mouldmen services (SPEC §8 C7).
IN_SERVICE_ZONES = {
    ServiceZone.SEQ,
    ServiceZone.GREATER_SYDNEY,
    ServiceZone.GREATER_MELBOURNE,
}

# Requesters Mouldmen accept bookings from (SPEC §8 C6).
AUTHORISED_REQUESTERS = {
    RequesterType.OWNER,
    RequesterType.PROPERTY_MANAGER,
}

CHECK_IDS = [f"C{i}" for i in range(1, 9)]

# A rendered PDF page counts as a photograph only when its source page is
# photographic — empty or trivial text layer (reviewer finding 4). 30
# non-whitespace characters allows a short caption on a scanned photo page
# while excluding any typed document (a17's quote-request form).
PHOTOGRAPHIC_PAGE_MAX_TEXT_CHARS = 30


def _is_usable_photo_asset(a: ImageAsset) -> bool:
    """Can this stored image satisfy C3's "≥1 photo" requirement (SPEC §8 C3)?

    Attachment photos and PDF-embedded rasters are photographs by provenance.
    A rendered page is a photograph only when its source page is a scan
    (empty/trivial text layer, e.g. golden g05); the rendered page of a typed
    form is a picture of a document, not of mould (reviewer finding 4 — a17
    auto-pushed with zero photographs in the submission). An unrecorded text
    layer (page_text_chars=None) cannot prove the page photographic.
    """
    if a.role in (ImageRole.ATTACHMENT, ImageRole.PDF_EMBEDDED):
        return True
    if a.role == ImageRole.RENDERED_PAGE:
        return (a.page_text_chars is not None
                and a.page_text_chars <= PHOTOGRAPHIC_PAGE_MAX_TEXT_CHARS)
    return False


def _ef_value(field):
    """Safely get an ExtractedField's value (may be None)."""
    return field.value if field is not None else None


def _check_c1(q: QuoteRequest) -> tuple[bool, List[str]]:
    """Single room stated: room_count_stated == 1 AND len(rooms_claimed) == 1."""
    stated = _ef_value(q.room_count_stated)
    claimed_count = len(q.rooms_claimed)
    if stated == 1 and claimed_count == 1:
        return True, []
    return False, ["room_count_not_one"]


def _check_c2(q: QuoteRequest) -> tuple[bool, List[str]]:
    """Assessment agrees: room_count_assessed == 1."""
    assessed = _ef_value(q.room_count_assessed)
    if assessed == 1:
        return True, []
    return False, ["room_count_ambiguous"]


def _check_c3(q: QuoteRequest, images: List[ImageAsset]) -> tuple[bool, List[str]]:
    """Photo consistency (SPEC §8 C3; reviewer findings 2 + round-4 finding 2).

    ≥1 photo with mould_visible whose image_hash corresponds to an actually
    stored image; all mould-visible photos share one room_type_guess matching
    the claimed room.

    The LLM's photo_assessment is an assertion — C3 must cross-check it against
    the images the pipeline actually stored (SPEC §4.1: confidence is derived,
    not asserted). A mould-visible assessment that references no stored image
    is a hallucination and **fails C3** (reviewer round-4 finding 2): a bad
    hash is itself evidence of extractor unreliability, and the model receives
    hash labels per image so it can mislabel, typo, or reference an
    embedded-image hash it was never sent. The earlier round-1 fix *dropped*
    such assessments and ran the consistency check over the grounded remainder
    — which let a hallucinated second-room assessment vanish and the gate
    pass. Per the spec's wording ("all mould-visible photos"), an ungrounded
    mould-visible assessment must fail C3, not disappear.
    """
    mould_photos = [p for p in q.photo_assessment if p.mould_visible]
    if not mould_photos:
        return False, ["no_usable_photos"]

    # Cross-check against actually-stored images. The router receives the
    # stored assets precisely so this is possible (SPEC §6.5 signature).
    stored_hashes = {a.hash for a in images}
    if not stored_hashes:
        # no images stored at all -> any photo_assessment is ungrounded
        return False, ["no_usable_photos"]

    # DECISION (reviewer round-4 finding 2): a mould-visible assessment whose
    # image_hash matches no stored image is a hallucination. It must FAIL C3,
    # not be silently dropped. Dropping it let a second-room hallucination
    # vanish and the gate pass AUTO_PUSH — a live-reachable hole.
    grounded = [p for p in mould_photos if p.image_hash in stored_hashes]
    ungrounded = [p for p in mould_photos if p.image_hash not in stored_hashes]
    if ungrounded:
        # If there are no grounded mould-visible photos at all, the gate has
        # nothing usable -> no_usable_photos. If some are grounded but others
        # are hallucinated, the bad hash is a consistency failure ->
        # photo_room_mismatch (the partial-hallucination case of round-4
        # finding 2). Either way the gate fails; it never silently drops.
        if not grounded:
            return False, ["no_usable_photos"]
        return False, ["photo_room_mismatch"]

    # Coverage — grounding must run in both directions (reviewer finding 3):
    # every image the extractor was actually *given* (attachments + rendered
    # pages; embedded only when no rendered pages — the exact
    # select_images_for_extraction set) must carry a photo_assessment entry.
    # An image the model was shown but never assessed could be the second
    # room; its absence from photo_assessment is a consistency failure, not
    # a free pass (a15: two photos stored, one assessed, routed AUTO_PUSH).
    assessed_hashes = {p.image_hash for p in q.photo_assessment}
    unassessed_given = [a for a in select_images_for_extraction(images)
                        if a.hash not in assessed_hashes]
    if unassessed_given:
        return False, ["photo_room_mismatch"]

    # Usable-photo universe (reviewer finding 4): "≥1 photo with
    # mould_visible" requires at least one grounded mould-visible assessment
    # on an image that is actually a photograph — attachment or pdf_embedded
    # always, a rendered page only when its source page is a scan. A
    # mould-visible assertion carried solely by the render of a typed form
    # is a picture of a document, not photographic evidence (a17).
    # Consistency below still runs over ALL grounded mould-visible photos, so
    # a form-page assertion alongside a real photo is checked, not dropped.
    usable_hashes = {a.hash for a in images if _is_usable_photo_asset(a)}
    if not any(p.image_hash in usable_hashes for p in grounded):
        return False, ["no_usable_photos"]

    # claimed room (only meaningful when exactly one claimed; C1 covers that,
    # but C3 is evaluated independently — if rooms_claimed != 1 we cannot match)
    if len(q.rooms_claimed) != 1:
        return False, ["photo_room_mismatch"]
    claimed_room = q.rooms_claimed[0].value

    guesses = set()
    for p in grounded:
        g = p.room_type_guess.value
        if g is None:
            # DECISION: absent room_type_guess on a mould-visible photo cannot
            # confirm consistency -> route to REVIEW (photo_room_mismatch).
            return False, ["photo_room_mismatch"]
        guesses.add(g)

    if len(guesses) != 1:
        return False, ["photo_room_mismatch"]
    if claimed_room is None or next(iter(guesses)) != claimed_room:
        return False, ["photo_room_mismatch"]
    return True, []


# Escalation signals the router derives deterministically from fields it already
# sees, independent of the LLM's escalation_signals list (SPEC §4.1; reviewer
# finding 3). The model may omit a flag; the rubric must not depend on it
# remembering. Derived signals are unioned with the model's asserted ones.
def _derived_escalation_signals(q: QuoteRequest) -> set[EscalationSignal]:
    derived: set[EscalationSignal] = set()
    # subfloor/cavity is inherently an escalation (SPEC §8 signal enum, golden
    # fixture 11). Derive it from any subfloor room claim or photo guess.
    subfloor = RoomType.SUBFLOOR
    if any(rc.value == subfloor for rc in q.rooms_claimed):
        derived.add(EscalationSignal.SUBFLOOR_OR_CAVITY)
    if any(p.room_type_guess.value == subfloor for p in q.photo_assessment):
        derived.add(EscalationSignal.SUBFLOOR_OR_CAVITY)
    return derived


def _check_c4(q: QuoteRequest) -> tuple[bool, List[str]]:
    """No escalation signals (SPEC §8 C4; reviewer finding 3).

    Combines the model's asserted escalation_signals with signals the router
    derives deterministically (e.g. subfloor_or_cavity from a subfloor room
    claim). Deriving in the router means the gate does not depend on the model
    remembering to flag an inherent escalation.
    """
    signals = set(q.escalation_signals) | _derived_escalation_signals(q)
    if not signals:
        return True, []
    # one reason per signal: escalation_<signal_value>
    reasons = [f"escalation_{s.value}" for s in signals]
    return False, reasons


def _check_c5(q: QuoteRequest) -> tuple[bool, List[str]]:
    """Mandatory fields: requester name + (phone or email) + full property
    address + urgency, all present with source != inferred."""
    missing: List[str] = []

    name = q.requester.name
    if not (name.present and name.source != Source.INFERRED):
        missing.append("requester_name")

    phone = q.requester.phone
    email = q.requester.email
    has_phone = phone.present and phone.source != Source.INFERRED
    has_email = email.present and email.source != Source.INFERRED
    if not (has_phone or has_email):
        missing.append("requester_contact")

    # full property address
    addr = q.property_address
    for fld in ("street", "suburb", "state", "postcode"):
        f = getattr(addr, fld)
        if not (f.present and f.source != Source.INFERRED):
            missing.append(f"address_{fld}")

    urgency = q.urgency
    if not (urgency.present and urgency.source != Source.INFERRED):
        missing.append("urgency")

    if missing:
        return False, [f"missing_required_fields:{','.join(missing)}"]
    return True, []


def _check_c6(q: QuoteRequest) -> tuple[bool, List[str]]:
    """Requester authorised: requester_type in {owner, property_manager}."""
    rt = q.requester_type.value
    if rt in AUTHORISED_REQUESTERS:
        return True, []
    return False, ["requester_not_authorised"]


def _check_c7(q: QuoteRequest) -> tuple[bool, List[str]]:
    """In service zone."""
    if q.service_zone in IN_SERVICE_ZONES:
        return True, []
    return False, ["out_of_service_zone"]


def _check_c8(q: QuoteRequest, cfg: Settings) -> tuple[bool, List[str]]:
    """Confidence floor: model_confidence_single_room >= confidence_floor."""
    floor = cfg.routing.confidence_floor
    if q.model_confidence_single_room >= floor:
        return True, []
    return False, ["low_model_confidence"]


def route(q: QuoteRequest, images: List[ImageAsset], cfg: Settings) -> RoutingDecision:
    """Apply the rubric. Pure: no I/O, no clock, no LLM.

    Returns a RoutingDecision with route = AUTO_PUSH iff every check passes,
    else REVIEW with the accumulated review_reasons. shadow_mode mirrors the
    config flag (default true, SPEC §4).

    ``images`` is the list of ImageAssets the pipeline actually stored; C3
    cross-checks the LLM's photo_assessment against it (SPEC §4.1, §6.5). A
    None/empty list means no stored evidence, so C3 cannot pass.
    """
    # Defensive: tolerate None (some tests construct calls directly). An empty
    # image set means C3 has nothing to ground photo_assessment against.
    image_list: List[ImageAsset] = images or []
    checks = {}
    reasons: List[str] = []

    for cid, fn in (
        ("C1", lambda: _check_c1(q)),
        ("C2", lambda: _check_c2(q)),
        ("C3", lambda: _check_c3(q, image_list)),
        ("C4", lambda: _check_c4(q)),
        ("C5", lambda: _check_c5(q)),
        ("C6", lambda: _check_c6(q)),
        ("C7", lambda: _check_c7(q)),
        ("C8", lambda: _check_c8(q, cfg)),
    ):
        ok, why = fn()
        checks[cid] = ok
        if not ok:
            reasons.extend(why)

    all_pass = all(checks[c] for c in CHECK_IDS)
    route_val = Route.AUTO_PUSH if all_pass else Route.REVIEW

    return RoutingDecision(
        route=route_val,
        checks=checks,
        review_reasons=reasons,
        shadow_mode=cfg.routing.shadow_mode,
    )
