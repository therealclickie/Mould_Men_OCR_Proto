"""Quote templating (SPEC §6.6).

Populates a bundled ``quote_template.docx`` with merge fields and emits a
Simpro-shaped ``simpro_stub.json``. A quote is generated for every email that
yields a valid extraction, including REVIEW-routed ones (the reviewer edits a
draft rather than starting cold).

Rate card lookup: ``config.rate_card[room_type][severity]``. GST arithmetic:
``total_ex = sum(line prices); gst = total_ex * gst_rate; total_inc = total_ex + gst``.
Quote reference: ``MM-<email_id[:8]>``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from docx import Document

from quote_intake.config import Settings
from quote_intake.models import QuoteRequest, Severity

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


def generate_quote(quote_request: QuoteRequest, out_dir, settings: Settings) -> Path:
    """Write quote.docx + simpro_stub.json; return the docx path.

    Called by the pipeline for every valid extraction (incl. REVIEW).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- simpro_stub.json ---
    stub = build_simpro_stub(quote_request, settings)
    (out_dir / "simpro_stub.json").write_text(
        json.dumps(stub, indent=2, sort_keys=True), encoding="utf-8")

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
