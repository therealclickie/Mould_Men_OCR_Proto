"""Content-addressed image storage (SPEC §6.3).

All images (email-attached photos, PDF-embedded images, rendered pages) are
normalized to PNG or JPEG (HEIC -> JPEG via pillow-heif) and written
content-addressed: ``images/<email_id>/<sha256[:16]>.<ext>``.

A per-email ``images/<email_id>/manifest.json`` lists every :class:`ImageAsset`
with hash, role, source file, page/xref, dimensions, original filename.

Idempotency (SPEC §6.3, SC-7): reprocessing the same email first deletes
``images/<email_id>/`` entirely, then writes fresh — no orphaned files.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image
import pillow_heif

from quote_intake.models import ImageAsset, ImageRole

log = logging.getLogger(__name__)

# Register HEIF/HEIC opener once on import.
pillow_heif.register_heif_opener()

# Extensions chosen by normalized format.
_EXT_BY_FORMAT = {
    "png": "png",
    "jpeg": "jpg",
    "jpg": "jpg",
    "heic": "jpg",   # HEIC normalised to JPEG
    "heif": "jpg",
    "jxl": "jpg",
    "webp": "png",   # normalise webp -> png (lossless-ish)
    "gif": "png",
    "bmp": "png",
    "tiff": "png",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _load_image(raw: bytes) -> Image.Image:
    buf = io.BytesIO(raw)
    img = Image.open(buf)
    # flatten palette/RGBA onto RGB for JPEG normalization when needed
    return img


def _normalize(raw: bytes, *, force_format: Optional[str] = None) -> Tuple[bytes, str, int, int]:
    """Normalize image bytes -> (normalized_bytes, ext, width, height).

    PNGs and JPEGs pass through (re-encoded canonically for determinism).
    HEIC/HEIF -> JPEG. Anything else -> PNG. ``force_format`` overrides for
    rendered-page PNGs (already PNG).
    """
    img = _load_image(raw)
    w, h = img.size

    if force_format:
        fmt = force_format
    else:
        # decide from the original format
        src_format = (img.format or "").lower()
        if src_format in ("heic", "heif", "jxl"):
            fmt = "jpeg"
        elif src_format == "jpeg":
            fmt = "jpeg"
        elif src_format == "png":
            fmt = "png"
        else:
            fmt = "png"

    out = io.BytesIO()
    if fmt == "jpeg":
        # JPEG has no alpha channel — flatten onto white background.
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            bg.paste(img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None)
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.save(out, format="JPEG", quality=92)
        ext = "jpg"
    else:
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGB")
        img.save(out, format="PNG")
        ext = "png"

    return out.getvalue(), ext, w, h


class ImageStore:
    """Content-addressed image store rooted at ``base_dir``.

    ``base_dir`` is typically ``<output_dir>/images``.
    """

    def __init__(self, base_dir):
        self.base_dir = Path(base_dir)

    def email_dir(self, email_id: str) -> Path:
        return self.base_dir / email_id

    def manifest_path(self, email_id: str) -> Path:
        return self.email_dir(email_id) / "manifest.json"

    def reset(self, email_id: str) -> None:
        """Delete-before-write: remove any prior dir for this email (SC-7)."""
        d = self.email_dir(email_id)
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    def store(
        self,
        email_id: str,
        raw: bytes,
        role: ImageRole,
        *,
        source_file: str = "",
        page: Optional[int] = None,
        xref: Optional[int] = None,
        bbox: Optional[List[float]] = None,
        original_filename: str = "",
        original_format: str = "",
        force_format: Optional[str] = None,
        page_text_chars: Optional[int] = None,
    ) -> ImageAsset:
        """Normalize, content-address, and store one image; return its ImageAsset."""
        norm_bytes, ext, w, h = _normalize(raw, force_format=force_format)
        digest = _sha256(norm_bytes)
        fname = f"{digest}.{ext}"
        rel = f"images/{email_id}/{fname}"
        dest = self.base_dir / email_id / fname
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(norm_bytes)
        return ImageAsset(
            hash=digest,
            role=role,
            source_file=source_file,
            page=page,
            xref=xref,
            bbox=bbox,
            width=w,
            height=h,
            format=original_format or ext,
            stored_path=rel,
            original_filename=original_filename,
            page_text_chars=page_text_chars,
        )

    def store_rendered_page_png(self, email_id: str, png_bytes: bytes,
                                *, source_file: str, page: int,
                                page_text_chars: Optional[int] = None) -> ImageAsset:
        """A rendered PDF page (already PNG) — pass through, force PNG.

        ``page_text_chars`` records the source page's text-layer size so C3
        can tell a photographic scan from a typed page (reviewer finding 4).
        """
        return self.store(
            email_id, png_bytes, ImageRole.RENDERED_PAGE,
            source_file=source_file, page=page,
            original_filename=f"page_{page}.png", original_format="png",
            force_format="png",
            page_text_chars=page_text_chars,
        )

    def store_attachment(self, email_id: str, raw: bytes,
                         *, filename: str) -> ImageAsset:
        """An email-attached photo (PNG/JPEG/HEIC)."""
        return self.store(
            email_id, raw, ImageRole.ATTACHMENT,
            source_file=filename, original_filename=filename,
        )

    def store_embedded(self, email_id: str, raw: bytes,
                       *, source_pdf: str, page: int, xref: int,
                       bbox: Optional[List[float]], original_format: str) -> ImageAsset:
        """An image embedded inside a PDF."""
        return self.store(
            email_id, raw, ImageRole.PDF_EMBEDDED,
            source_file=source_pdf, page=page, xref=xref, bbox=bbox,
            original_filename=f"{source_pdf}_p{page}_x{xref}.{original_format}",
            original_format=original_format,
        )

    def write_manifest(self, email_id: str, assets: List[ImageAsset]) -> Path:
        """Write manifest.json for this email; return its path."""
        d = self.email_dir(email_id)
        d.mkdir(parents=True, exist_ok=True)
        path = self.manifest_path(email_id)
        data = {
            "email_id": email_id,
            "images": [a.model_dump(mode="json") for a in assets],
        }
        # sort by (role, hash) for byte-stable manifest (SC-7)
        data["images"].sort(key=lambda a: (a["role"], a["hash"]))
        path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        return path

    def read_manifest(self, email_id: str) -> dict:
        path = self.manifest_path(email_id)
        return json.loads(path.read_text(encoding="utf-8"))
