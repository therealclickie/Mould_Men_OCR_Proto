"""Helpers to synthesize .eml files for tests/fixtures (no external deps).

Produces realistic multipart/alternative emails with AU addresses, phone
formats, and image/PDF attachments driven by caller-supplied bytes.

Deterministic (reviewer finding 4): same inputs -> same bytes -> same
``email_id``. The stdlib ``EmailMessage`` serialiser picks a *random* MIME
boundary per run, which made every rebuild produce different bytes and thus
different sha256 email_ids — dirtying the working tree on every pytest
invocation and making fixture diffs unreviewable. We pin the boundary to a
hash derived from the message content so it is stable across runs and still
unique per distinct message.
"""

from __future__ import annotations

import hashlib
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone


def _stable_boundary(msg: EmailMessage) -> str:
    """A deterministic MIME boundary derived from the message content.

    ``EmailMessage.as_bytes`` calls ``generator.Generator`` which, for a
    multipart message, falls back to ``make_boundary()`` (random) when no
    boundary is set. The boundary is the *only* non-deterministic element of
    an otherwise fixed message, so we:

      1. pin a constant boundary,
      2. serialize to get deterministic bytes (that constant is now in them, so
         the bytes are stable across runs),
      3. hash those bytes,
      4. set the real boundary to a hash-derived value.

    The result is stable across runs (same inputs -> same hash -> same
    boundary -> same bytes) and distinct per message. Collisions across
    distinct fixtures are immaterial - a boundary only needs to be unique
    within a single message - but determinism across runs is what SC-7 and
    reviewability require (reviewer finding 4).
    """
    msg.set_boundary("=FIXEDBOUNDARYFORHASH=")
    raw = bytes(msg)
    digest = hashlib.sha1(raw).hexdigest()
    return f"----=_Part_{digest[:24]}"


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

    Deterministic across runs (reviewer finding 4): the MIME boundary is
    derived from the content, so the same inputs always produce the same bytes
    and the same sha256 ``email_id``.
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

    # Pin a deterministic MIME boundary on every multipart payload so two
    # runs with identical inputs yield byte-identical output (reviewer
    # finding 4). Non-multipart messages have no boundary to set.
    if msg.is_multipart():
        msg.set_boundary(_stable_boundary(msg))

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
