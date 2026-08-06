"""Quote templating (SPEC §6.6).

Populates a bundled ``quote_template.docx`` with merge fields and emits a
Simpro-shaped ``simpro_stub.json``. A quote is generated for every email that
yields a valid extraction, including REVIEW-routed ones (the reviewer edits a
draft rather than starting cold).

Also emits ``private_quote_request.json`` — a DRAFT of the downstream system's
PrivateQuoteRequest shape (FIX_TASKS task 5). This mirrors an external
contract that is not yet finalised; the mapping is deliberately conservative
and any mapping error omits the file and logs a reason rather than failing the
pipeline.

Rate card lookup: ``config.rate_card[room_type][severity]``. GST arithmetic:
``total_ex = sum(line prices); gst = total_ex * gst_rate; total_inc = total_ex + gst``.
Quote reference: ``MM-<email_id[:8]>``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from docx import Document

from quote_intake.config import Settings
from quote_intake.models import (
    EscalationSignal, QuoteRequest, RequesterType, Route, RoutingDecision,
    Severity, Source,
)

log = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "quote_template.docx"


def quote_ref(email_id: str) -> str:
    """SPEC §6.6: quote reference MM-<email_id[:8]>."""
    return f"MM-{email_id[:8]}"


def _ef_value(field) -> str:
    v = field.value if field is not None else None
    return v if v is not None else ""


def _primary_room(q: QuoteRequest) -> str:
    if q.rooms_claimed:
        v = q.rooms_claimed[0].value
        return v.value if v else "other"
    return "other"


def _primary_severity(q: QuoteRequest) -> str:
    """Use the first mould-visible photo's severity guess; else 'moderate'."""
    for p in q.photo_assessment:
        if p.mould_visible:
            return p.severity_guess.value if p.severity_guess else "moderate"
    return "moderate"


def _rate_lookup(settings: Settings, room: str, severity: str) -> float:
    room_card = settings.rate_card.get(room, {})
    return float(room_card.get(severity, room_card.get("moderate", 0)))


def _site_line(q: QuoteRequest) -> str:
    a = q.property_address
    parts = [_ef_value(a.unit), _ef_value(a.street), _ef_value(a.suburb),
             _ef_value(a.state), _ef_value(a.postcode)]
    return ", ".join(p for p in parts if p)


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _replace_placeholders(doc: Document, mapping: dict[str, str]) -> None:
    """Replace {{key}} placeholders across paragraphs + table cells."""
    def _repl(text: str) -> str:
        for k, v in mapping.items():
            text = text.replace(f"{{{{{k}}}}}", v)
        return text

    for para in doc.paragraphs:
        if para.text:
            para.text = _repl(para.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    if para.text:
                        para.text = _repl(para.text)


def build_simpro_stub(q: QuoteRequest, settings: Settings) -> dict:
    """Build the Simpro-shaped JSON stub (SPEC §6.6)."""
    room = _primary_room(q)
    sev = _primary_severity(q)
    rate = _rate_lookup(settings, room, sev)
    gst_rate = settings.gst_rate
    total_ex = round(rate, 2)
    gst = round(total_ex * gst_rate, 2)
    total_inc = round(total_ex + gst, 2)

    a = q.property_address
    rt = q.requester_type.value
    return {
        "customer": {
            "name": _ef_value(q.requester.name),
            "email": _ef_value(q.requester.email),
            "phone": _ef_value(q.requester.phone),
            "type": rt.value if rt else "unknown",
        },
        "site": {
            "street": _ef_value(a.street),
            "unit": _ef_value(a.unit),
            "suburb": _ef_value(a.suburb),
            "state": _ef_value(a.state),
            "postcode": _ef_value(a.postcode),
        },
        "quote": {
            "quote_reference": quote_ref(q.email_id),
            "room_type": room,
            "severity": sev,
            "sections": [
                {
                    "cost_centres": [
                        {
                            "description": f"Mould treatment — {room} ({sev})",
                            "quantity": 1,
                            "unit_price_ex_tax": total_ex,
                        }
                    ]
                }
            ],
            "total_ex_tax": total_ex,
            "gst": gst,
            "total_inc_tax": total_inc,
            "gst_rate": gst_rate,
        },
    }


def _split_name(full: str) -> tuple[str, str]:
    """Split a full name into (firstName, lastName).

    Last token is the lastName, the rest is the firstName. Empty input yields
    ("", ""). A single token yields (token, "").
    """
    parts = (full or "").strip().split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return " ".join(parts[:-1]), parts[-1]


def _role_for_payload(rt: RequesterType | None) -> str:
    """Map requester_type to the payload role enum (owner|property_manager|
    tenant|commercial). Defaults to owner per FIX_TASKS task 5."""
    v = rt.value if rt is not None else None
    if v == RequesterType.PROPERTY_MANAGER.value:
        return "property_manager"
    if v == RequesterType.TENANT.value:
        return "tenant"
    if v == RequesterType.COMMERCIAL.value:
        return "commercial"
    return "owner"  # default (incl. unknown)


def _visible_mould(q: QuoteRequest) -> bool:
    """True when any photo_assessment has mould_visible."""
    return any(p.mould_visible for p in q.photo_assessment)


def _payload_rooms(q: QuoteRequest) -> list[dict]:
    """Map rooms_claimed + escalation signals to the payload rooms list.

    Each room: {roomType, locations: [], hasWaterLeak}. hasWaterLeak is true
    when a water_damage escalation signal is present (the leak narrative
    crosses rooms). locations is left empty — granular within-room locations
    are a future field, not yet extracted.
    """
    has_water = EscalationSignal.WATER_DAMAGE in q.escalation_signals
    seen: set[str] = set()
    rooms: list[dict] = []
    for r in q.rooms_claimed:
        v = r.value
        rt = v.value if v is not None else None
        if rt is None or rt in seen:
            continue
        seen.add(rt)
        rooms.append({"roomType": rt, "locations": [], "hasWaterLeak": has_water})
    return rooms


def _extra_notes_prefix(q: QuoteRequest,
                        decision: Optional[RoutingDecision]) -> str:
    """The extraNotes field MUST begin with the routing decision and confidence
    (FIX_TASKS task 5), e.g. "Automated intake - route: REVIEW; confidence
    single-room: 0.82; reasons: ...")."""
    route = decision.route.value if decision is not None else "REVIEW"
    reasons = ", ".join(decision.review_reasons) if decision is not None else ""
    reasons_clause = f"; reasons: {reasons}" if reasons else "; reasons: none"
    return (f"Automated intake - route: {route}; confidence single-room: "
            f"{q.model_confidence_single_room:.2f}{reasons_clause}")


def build_private_quote_request(
    q: QuoteRequest, settings: Settings,
    decision: Optional[RoutingDecision] = None,
) -> dict:
    """Build the DRAFT PrivateQuoteRequest payload (FIX_TASKS task 5).

    DRAFT — this shape mirrors an external downstream contract that is not yet
    finalised; field names and structure are provisional pending integration
    answers. Validation errors in mapping must never fail the pipeline (the
    caller wraps this in a try/except and omits the file on failure).
    """
    full_name = _ef_value(q.requester.name)
    first, last = _split_name(full_name)
    rt = q.requester_type.value
    role = _role_for_payload(rt)

    a = q.property_address
    payload = {
        "firstName": first,
        "lastName": last,
        "email": _ef_value(q.requester.email),
        "phone": _ef_value(q.requester.phone),
        "streetAddress": _ef_value(a.street),
        "suburb": _ef_value(a.suburb),
        "state": _ef_value(a.state),
        "postcode": _ef_value(a.postcode),
        "role": role,
        # companyName when PM/commercial
        "companyName": _ef_value(q.company.name) if role in (
            "property_manager", "commercial") else "",
        # pm*/tenant* contact fields when present. The requester's own
        # identity is in `requester` above; secondary_contacts holds *other*
        # parties (e.g. a tenant when a PM submits, or a tenant/owner when the
        # other submits). Map secondary contacts to the role-appropriate list:
        # a PM's secondary contacts are tenants; an owner's may be tenants too.
        "pmContacts": [
            {"name": _ef_value(c.name), "phone": _ef_value(c.phone),
             "email": _ef_value(c.email)}
            for c in q.secondary_contacts
        ] if role in ("owner", "tenant", "commercial") else [],
        "tenantContacts": [
            {"name": _ef_value(c.name), "phone": _ef_value(c.phone),
             "email": _ef_value(c.email)}
            for c in q.secondary_contacts
        ] if role in ("property_manager", "owner") else [],
        "visibleMould": _visible_mould(q),
        "rooms": _payload_rooms(q),
        "smellInOtherRooms": EscalationSignal.SPREADING_LANGUAGE in q.escalation_signals,
        "recentLeaks": EscalationSignal.WATER_DAMAGE in q.escalation_signals,
        "pre1980": bool(q.pre_1980.value) if q.pre_1980.value is not None else False,
        "urgency": (q.urgency.value.value if q.urgency.value is not None
                    and hasattr(q.urgency.value, "value") else
                    (q.urgency.value or "unknown")),
        "extraNotes": _extra_notes_prefix(q, decision),
        "requestId": q.email_id,  # deterministic per email
        "photoPaths": [],  # left empty; staging is out of scope (FIX_TASKS)
    }
    return payload


def generate_quote(quote_request: QuoteRequest, out_dir, settings: Settings,
                   decision: Optional[RoutingDecision] = None) -> Path:
    """Write quote.docx + simpro_stub.json + private_quote_request.json; return
    the docx path.

    Called by the pipeline for every valid extraction (incl. REVIEW).
    ``decision`` (optional) supplies the routing decision/confidence that
    prefixes the draft payload's extraNotes (FIX_TASKS task 5).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- simpro_stub.json ---
    stub = build_simpro_stub(quote_request, settings)
    (out_dir / "simpro_stub.json").write_text(
        json.dumps(stub, indent=2, sort_keys=True), encoding="utf-8")

    # --- private_quote_request.json (DRAFT external contract, task 5) ---
    # Mapping errors must never fail the pipeline: fall back to omitting the
    # file and logging a reason rather than raising (FIX_TASKS task 5).
    try:
        pqr = build_private_quote_request(quote_request, settings, decision)
        (out_dir / "private_quote_request.json").write_text(
            json.dumps(pqr, indent=2, sort_keys=True), encoding="utf-8")
    except Exception as exc:
        log.info("private_quote_request mapping failed for %s: %s",
                 quote_request.email_id, exc)

    # --- quote.docx from template ---
    room = _primary_room(quote_request)
    sev = _primary_severity(quote_request)
    rate = _rate_lookup(settings, room, sev)
    gst_rate = settings.gst_rate
    total_ex = round(rate, 2)
    gst = round(total_ex * gst_rate, 2)
    total_inc = round(total_ex + gst, 2)

    line_items = f"Mould treatment — {room} ({sev})\t1\t${total_ex:.2f}"

    doc = Document(str(TEMPLATE_PATH))
    mapping = {
        "quote_ref": quote_ref(quote_request.email_id),
        "date": _today(),
        "customer_name": _ef_value(quote_request.requester.name),
        "customer_phone": _ef_value(quote_request.requester.phone),
        "customer_email": _ef_value(quote_request.requester.email),
        "site": _site_line(quote_request),
        "room": room,
        "severity": sev,
        "line_items": line_items,
        "total_ex_tax": f"${total_ex:.2f}",
        "gst": f"${gst:.2f}",
        "total_inc_gst": f"${total_inc:.2f}",
    }
    _replace_placeholders(doc, mapping)
    docx_path = out_dir / "quote.docx"
    doc.save(str(docx_path))
    return docx_path
