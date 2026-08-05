"""Helpers to synthesize .eml files for tests/fixtures (no external deps).

Produces realistic multipart/alternative emails with AU addresses, phone
formats, and image/PDF attachments driven by caller-supplied bytes.
"""

from __future__ import annotations

import base64
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone


def build_eml(
    *,
    subject: str,
    from_addr: str,
    to_addr: str = "quotes@mouldmen.com.au",
    date: datetime | None = None,
    body_text: str | None = None,
    body_html: str | None = None,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> bytes:
    """Build a .eml as bytes.

    attachments: list of (filename, mime, raw_bytes). Images/PDFs are base64
    encoded as real MIME attachments.
    """
    if date is None:
        date = datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Date"] = format_datetime(date)

    if body_html and not body_text:
        msg.set_content(body_html, subtype="html")
    elif body_text and not body_html:
        msg.set_content(body_text)
    elif body_text and body_html:
        msg.set_content(body_text)
        msg.add_alternative(body_html, subtype="html")
    else:
        msg.set_content("")

    for filename, mime, content in attachments or []:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(
            content,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=filename,
        )

    return bytes(msg)


def png_bytes(width: int, height: int, color: tuple[int, int, int] = (200, 50, 50)) -> bytes:
    """A minimal real PNG of the given size (solid color)."""
    # local import to keep this module light
    from PIL import Image
    import io
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def jpeg_bytes(width: int, height: int, color: tuple[int, int, int] = (50, 50, 200)) -> bytes:
    from PIL import Image
    import io
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def heic_bytes(width: int = 100, height: int = 100) -> bytes:
    """A real HEIC image (via pillow-heif)."""
    from PIL import Image
    import pillow_heif
    import io
    pillow_heif.register_heif_opener()
    img = Image.new("RGB", (width, height), (20, 120, 20))
    buf = io.BytesIO()
    img.save(buf, format="HEIF")
    return buf.getvalue()
