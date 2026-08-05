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
from quote_intake.models import (
    EscalationSignal,
    ImageAsset,
    QuoteRequest,
    RequesterType,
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


def _check_c3(q: QuoteRequest) -> tuple[bool, List[str]]:
    """Photo consistency.

    ≥1 photo with mould_visible; all mould-visible photos share one
    room_type_guess matching the claimed room.
    """
    mould_photos = [p for p in q.photo_assessment if p.mould_visible]
    if not mould_photos:
        return False, ["no_usable_photos"]

    # claimed room (only meaningful when exactly one claimed; C1 covers that,
    # but C3 is evaluated independently — if rooms_claimed != 1 we cannot match)
    if len(q.rooms_claimed) != 1:
        return False, ["photo_room_mismatch"]
    claimed_room = q.rooms_claimed[0].value

    guesses = set()
    for p in mould_photos:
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


def _check_c4(q: QuoteRequest) -> tuple[bool, List[str]]:
    """No escalation signals."""
    if not q.escalation_signals:
        return True, []
    # one reason per signal: escalation_<signal_value>
    reasons = [f"escalation_{s.value}" for s in q.escalation_signals]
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
    """
    checks = {}
    reasons: List[str] = []

    for cid, fn in (
        ("C1", lambda: _check_c1(q)),
        ("C2", lambda: _check_c2(q)),
        ("C3", lambda: _check_c3(q)),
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
