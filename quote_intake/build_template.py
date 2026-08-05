"""Generate the bundled quote template (quote_template.docx).

Run: python -m quote_intake.build_template
Produces quote_intake/templates/quote_template.docx with placeholder merge
fields the templater replaces: {{quote_ref}}, {{customer_name}}, {{site}},
{{room}}, {{severity}}, {{line_items}}, {{total_ex_tax}}, {{gst}},
{{total_inc_gst}}, {{date}}.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document


def build_template(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()

    # Title
    h = doc.add_heading("Mouldmen Quote", level=1)

    doc.add_paragraph("Quote Reference: {{quote_ref}}")
    doc.add_paragraph("Date: {{date}}")

    doc.add_heading("Customer", level=2)
    doc.add_paragraph("Name: {{customer_name}}")
    doc.add_paragraph("Phone: {{customer_phone}}")
    doc.add_paragraph("Email: {{customer_email}}")

    doc.add_heading("Site", level=2)
    doc.add_paragraph("Address: {{site}}")

    doc.add_heading("Scope", level=2)
    doc.add_paragraph("Room: {{room}}")
    doc.add_paragraph("Severity: {{severity}}")

    doc.add_heading("Line Items", level=2)
    # line items table populated by templater
    doc.add_paragraph("{{line_items}}")

    doc.add_heading("Totals", level=2)
    doc.add_paragraph("Total ex tax: {{total_ex_tax}}")
    doc.add_paragraph("GST: {{gst}}")
    doc.add_paragraph("Total inc GST: {{total_inc_gst}}")

    doc.save(str(path))


def main():
    here = Path(__file__).resolve().parent
    out = here / "templates" / "quote_template.docx"
    build_template(out)
    print(f"built {out}")


if __name__ == "__main__":
    main()
