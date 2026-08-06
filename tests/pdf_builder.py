"""Helpers to synthesize PDFs for tests/fixtures using PyMuPDF.

Builds: text-layer PDFs, image-only (scanned) PDFs, PDFs with embedded images,
multi-page PDFs, and a corrupt/truncated PDF.
"""

from __future__ import annotations

import hashlib
import io
import re
from PIL import Image
import fitz


def _deterministic_bytes(data: bytes) -> bytes:
    """Replace the random trailer ``/ID`` PyMuPDF stamps into every PDF with a
    value derived from the (deterministic) content before it, so the same
    inputs always yield the same bytes and thus the same fixture email_ids
    (reviewer finding 2 — rebuilds must reproduce committed fixtures
    byte-for-byte). The replacement is length-preserving, so xref offsets in
    the file stay valid.
    """
    def _sub(m: re.Match) -> bytes:
        digest = hashlib.sha256(data[:m.start()]).hexdigest().upper().encode()
        id1 = digest[:len(m.group(1))]
        id2 = digest[len(m.group(1)):len(m.group(1)) + len(m.group(2))]
        return b"/ID[<" + id1 + b"><" + id2 + b">]"

    return re.sub(rb"/ID\[<([0-9A-Fa-f]+)><([0-9A-Fa-f]+)>\]", _sub, data)


def text_pdf(text: str = "Hello PDF world", *, pages: int = 1) -> bytes:
    """A PDF with a text layer (and no images)."""
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)  # A4
        page.insert_text((72, 72), text + (f" page {i+1}" if pages > 1 else ""),
                         fontsize=12)
    return _deterministic_bytes(doc.tobytes())


def image_only_pdf(img_bytes: bytes | None = None) -> bytes:
    """A scanned/image-only PDF: a full-page image, no text layer."""
    if img_bytes is None:
        img_bytes = _solid_png(400, 300)
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(0, 0, 595, 842), stream=img_bytes)
    return _deterministic_bytes(doc.tobytes())


def pdf_with_embedded_images(images: list[bytes] | None = None) -> bytes:
    """A PDF embedding the given PNG/JPEG images on page 1."""
    if not images:
        images = [_solid_png(200, 200, (255, 0, 0)), _solid_png(120, 120, (0, 255, 0))]
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "PDF with photos", fontsize=12)
    x = 72
    for img in images:
        page.insert_image(fitz.Rect(x, 100, x + 150, 250), stream=img)
        x += 170
    return _deterministic_bytes(doc.tobytes())


def multi_page_pdf(n: int, *, with_images: bool = False) -> bytes:
    """An n-page PDF; optionally embeds a small image on each page."""
    doc = fitz.open()
    for i in range(n):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {i+1} of {n}", fontsize=12)
        if with_images:
            page.insert_image(fitz.Rect(72, 100, 222, 250),
                              stream=_solid_png(150, 150))
    return _deterministic_bytes(doc.tobytes())


def corrupt_pdf() -> bytes:
    """Truncated/garbage bytes that are not a valid PDF."""
    return b"%PDF-1.4\nthis is truncated and broken\x00\xff not a real pdf"


def _solid_png(w: int, h: int, color=(200, 50, 50)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()
