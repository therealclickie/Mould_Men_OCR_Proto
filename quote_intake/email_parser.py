"""Email parsing (SPEC §6.1).

Input: path to a ``.eml`` file. Uses stdlib ``email`` with ``policy.default``.
Output: :class:`ParsedEmail` with body_text, attachments, and a content-hash
``email_id`` (sha256 of raw bytes, first 16 hex chars).

Unsupported attachment types (e.g. ``.docx``, ``.zip``) are logged via the
returned ``ParsedEmail`` and skipped — never fatal. Malformed ``.eml`` yields a
``ParsedEmail`` with ``parse_error`` set; it never raises to the caller.
"""

from __future__ import annotations

import hashlib
import logging
import re
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from typing import List, Tuple

from quote_intake.models import Attachment, ParsedEmail

log = logging.getLogger(__name__)

# Supported attachment MIME / extension set. Everything else is skipped.
SUPPORTED_EXT = {
    ".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif",
}
SUPPORTED_MIME_PREFIXES = (
    "image/",
    "application/pdf",
)


def _strip_html(html: str) -> str:
    """Minimal HTML -> text tag strip (SPEC §6.1: no external HTML libs).

    Decodes common entities and collapses whitespace. Intentionally simple.
    """
    # drop script/style blocks
    html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", html)
    # <br> and block closers -> newlines
    html = re.sub(r"(?i)<br\s*/?>", "\n", html)
    html = re.sub(r"(?i)</(p|div|tr|li|h[1-6])>", "\n", html)
    # strip remaining tags
    text = re.sub(r"(?s)<[^>]+>", "", html)
    # basic entity decode
    text = (text.replace("&nbsp;", " ")
            .replace("&amp;", "&")
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", '"')
            .replace("&#39;", "'"))
    # collapse whitespace per line
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _is_supported(filename: str, mime: str) -> bool:
    ext = Path(filename).suffix.lower()
    if ext in SUPPORTED_EXT:
        return True
    # fall back to mime for extensionless attachments
    return mime.lower().startswith(SUPPORTED_MIME_PREFIXES)


def _split_from(from_addr: str) -> tuple[str, str]:
    """Split a From header into (display_name, email) (FIX_TASKS task 4).

    Uses stdlib ``email.utils.parseaddr``. For ``"Jane Smith <jane@x.com.au>"``
    returns ``("Jane Smith", "jane@x.com.au")``. For a bare address returns
    ``("", "jane@x.com.au")``. For an empty/garbage header returns ``("", "")``.
    The display name is the part most requesters put only in the From header
    (sign-off-only bodies); capturing it lets the extractor populate
    ``requester.name`` with source ``form`` rather than leaving it absent.
    """
    name, addr = parseaddr(from_addr or "")
    return name or "", addr or ""


def _get_body_text(msg) -> str:
    """Prefer text/plain; else HTML->text via minimal tag-strip."""
    if msg.is_multipart():
        text_part = None
        html_part = None
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = part.get_content_disposition()
            # only consider inline body parts (attachments have disposition)
            if disp == "attachment":
                continue
            if ctype == "text/plain" and text_part is None:
                try:
                    text_part = part.get_content()
                except Exception:
                    text_part = None
            elif ctype == "text/html" and html_part is None:
                try:
                    html_part = part.get_content()
                except Exception:
                    html_part = None
        if text_part:
            return text_part
        if html_part:
            return _strip_html(html_part)
        return ""
    # not multipart
    ctype = msg.get_content_type()
    try:
        content = msg.get_content()
    except Exception:
        return ""
    if ctype == "text/html":
        return _strip_html(content)
    return content if isinstance(content, str) else str(content)


# Extension synthesised for filename-less image parts, by MIME subtype.
_EXT_BY_IMAGE_SUBTYPE = {
    "jpeg": "jpg", "jpg": "jpg", "png": "png", "heic": "heic",
    "heif": "heif", "gif": "gif", "webp": "webp",
}


def _synthesise_image_filename(part, index: int) -> str:
    """A stable filename for an image part that carries none (SPEC §2 goal 2).

    Phone mail clients commonly send photos as inline parts with only a
    Content-ID (or nothing at all). Derive a name from the Content-ID when
    present, else from the part's position, so the image can be stored and
    referenced in the manifest.
    """
    ctype = (part.get_content_type() or "image/jpeg").lower()
    subtype = ctype.partition("/")[2]
    ext = _EXT_BY_IMAGE_SUBTYPE.get(subtype, subtype or "bin")
    cid = (part.get("Content-ID") or "").strip().strip("<>")
    if cid:
        stem = re.sub(r"[^A-Za-z0-9._-]", "_", cid)[:64]
        return f"{stem}.{ext}"
    return f"inline_image_{index}.{ext}"


def _collect_attachments(msg) -> Tuple[List[Attachment], List[str], List[str]]:
    """Walk the message collecting supported attachments.

    Returns ``(atts, skipped, failed_images)``.

    Image parts (``image/*`` content type or a supported image extension) are
    collected regardless of Content-Disposition — ``attachment``, ``inline``,
    or none — because phone mail clients routinely embed photos as inline
    parts (SPEC §2 goal 2: extract *every* image; reviewer finding 11).
    Filename-less image parts get a synthesised name from the Content-ID or
    part index. Non-image parts keep the original attachment-only handling.

    ``failed_images`` records image parts whose payload could not be decoded
    at all — the pipeline must force REVIEW on those (SPEC §4.2: no error
    state may yield AUTO_PUSH; reviewer findings 5 + 11), never drop them
    silently.
    """
    atts: List[Attachment] = []
    skipped: List[str] = []
    failed_images: List[str] = []
    image_index = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = part.get_content_disposition()
        filename = part.get_filename() or ""
        ctype = (part.get_content_type() or "").lower()
        is_image = (ctype.startswith("image/")
                    or Path(filename).suffix.lower() in SUPPORTED_EXT - {".pdf"})
        if is_image:
            image_index += 1
        if not is_image and disp != "attachment":
            continue  # body text / alternative parts
        if not filename:
            if not is_image:
                continue
            filename = _synthesise_image_filename(part, image_index)
        try:
            payload = part.get_payload(decode=True)
        except Exception:
            if is_image:
                failed_images.append(filename)
            else:
                skipped.append(filename or "<unknown>")
            continue
        if payload is None:
            if is_image:
                # an image part with an undecodable/absent payload must be
                # recorded, not vanish (reviewer finding 11)
                failed_images.append(filename)
            continue
        mime = part.get_content_type() or "application/octet-stream"
        if not _is_supported(filename, mime):
            log.info("skipping unsupported attachment %r (%s)", filename, mime)
            skipped.append(filename)
            continue
        atts.append(Attachment(filename=filename, mime=mime, content=payload))
    return atts, skipped, failed_images


def parse_eml(path) -> ParsedEmail:
    """Parse a .eml file into a :class:`ParsedEmail`.

    Never raises on malformed input: returns a ParsedEmail with
    ``parse_error`` set so the pipeline can route to REVIEW (SPEC §6.1).
    """
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        # DECISION: file-read failure is a parse_error, routed to REVIEW.
        return ParsedEmail(
            email_id="",
            parse_error=f"read_error:{exc}",
            raw_bytes=b"",
        )

    email_id = hashlib.sha256(raw).hexdigest()[:16]

    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception as exc:
        # DECISION: any parse failure -> parse_error, never raise to caller.
        return ParsedEmail(
            email_id=email_id,
            parse_error=f"parse_error:{exc}",
            raw_bytes=raw,
        )

    # A message that parsed but has no headers at all is likely malformed.
    if not msg.items():
        return ParsedEmail(
            email_id=email_id,
            parse_error="parse_error:empty_message",
            raw_bytes=raw,
        )

    subject = msg.get("subject", "") or ""
    from_addr = msg.get("from", "") or ""
    from_display_name, from_email = _split_from(str(from_addr))
    date = msg.get("date", "") or ""

    try:
        body_text = _get_body_text(msg)
    except Exception as exc:
        # DECISION: body extraction failure -> parse_error (REVIEW), not fatal.
        return ParsedEmail(
            email_id=email_id,
            subject=str(subject),
            from_addr=str(from_addr),
            from_display_name=from_display_name,
            from_email=from_email,
            date=str(date),
            parse_error=f"parse_error:body:{exc}",
            raw_bytes=raw,
        )

    atts, skipped, failed_images = _collect_attachments(msg)
    if skipped:
        log.info("email %s skipped attachments: %s", email_id, skipped)
    if failed_images:
        log.warning("email %s image parts failed to decode: %s",
                    email_id, failed_images)

    return ParsedEmail(
        email_id=email_id,
        subject=str(subject),
        from_addr=str(from_addr),
        from_display_name=from_display_name,
        from_email=from_email,
        date=str(date),
        body_text=body_text,
        attachments=atts,
        failed_image_parts=failed_images,
        raw_bytes=raw,
    )
