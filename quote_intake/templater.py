"""Quote templating (SPEC §6.6) — minimal stub.

Full implementation lands in the templater module build step. This stub writes
a simpro_stub.json and a placeholder quote.docx so the pipeline can run
end-to-end before the real templater is wired.
"""

from __future__ import annotations

import json
from pathlib import Path

from quote_intake.config import Settings
from quote_intake.models import QuoteRequest


def _quote_ref(email_id: str) -> str:
    return f"MM-{email_id[:8]}"


def _severity(q: QuoteRequest) -> str:
    # use the first photo assessment's severity guess, else "moderate"
    for p in q.photo_assessment:
        if p.mould_visible:
            return p.severity_guess.value if p.severity_guess else "moderate"
    return "moderate"


def _room_type(q: QuoteRequest) -> str:
    if q.rooms_claimed:
        v = q.rooms_claimed[0].value
        return v.value if v else "other"
    return "other"


def generate_quote(quote_request: QuoteRequest, out_dir: Path, settings: Settings) -> None:
    """Write quote.docx + simpro_stub.json for a valid extraction (SPEC §6.6)."""
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- simpro_stub.json (Simpro-shaped) ---
    addr = quote_request.property_address
    cust_name = quote_request.requester.name.value or ""
    cust_email = quote_request.requester.email.value or ""
    cust_phone = quote_request.requester.phone.value or ""

    room = _room_type(quote_request)
    sev = _severity(quote_request)
    rate = settings.rate_card.get(room, {}).get(sev, 0)
    gst = settings.gst_rate
    total_inc = round(rate * (1 + gst), 2)
    total_ex = float(rate)

    stub = {
        "customer": {
            "name": cust_name,
            "email": cust_email,
            "phone": cust_phone,
            "type": quote_request.requester_type.value.value
                    if quote_request.requester_type.value else "unknown",
        },
        "site": {
            "street": addr.street.value or "",
            "unit": addr.unit.value or "",
            "suburb": addr.suburb.value or "",
            "state": addr.state.value or "",
            "postcode": addr.postcode.value or "",
        },
        "quote": {
            "quote_reference": _quote_ref(quote_request.email_id),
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
            "total_inc_tax": total_inc,
            "gst_rate": gst,
        },
    }
    (out_dir / "simpro_stub.json").write_text(
        json.dumps(stub, indent=2, sort_keys=True), encoding="utf-8")

    # --- quote.docx (minimal; real merge-field template lands in templater build) ---
    try:
        from docx import Document
        doc = Document()
        doc.add_heading("Mouldmen Quote", level=1)
        doc.add_paragraph(f"Quote Reference: {_quote_ref(quote_request.email_id)}")
        doc.add_paragraph(f"Customer: {cust_name}")
        a_line = ", ".join(x for x in [
            addr.street.value, addr.suburb.value, addr.state.value, addr.postcode.value
        ] if x)
        doc.add_paragraph(f"Site: {a_line}")
        doc.add_paragraph(f"Room: {room}")
        doc.add_paragraph(f"Severity: {sev}")
        doc.add_paragraph(f"Line item: Mould treatment — {room} ({sev})")
        doc.add_paragraph(f"Total ex tax: ${total_ex:.2f}")
        doc.add_paragraph(f"GST ({gst*100:.0f}%): ${total_inc - total_ex:.2f}")
        doc.add_paragraph(f"Total inc GST: ${total_inc:.2f}")
        doc.save(str(out_dir / "quote.docx"))
    except Exception:
        # DECISION: docx generation failure is non-fatal; simpro_stub still written.
        # The pipeline handles templater failure separately.
        pass
