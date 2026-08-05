"""PDF processing (SPEC §6.2).

For each PDF attachment:
- text layer: per-page text via PyMuPDF
- rendered pages: every page -> PNG at ``pdf.render_dpi``, capped at
  ``pdf.max_pages`` (beyond cap -> flag ``pdf_page_cap_exceeded``)
- embedded images: every raster via ``page.get_images(full=True)`` +
  ``doc.extract_image(xref)``, recording source pdf, page, xref, bbox, dims,
  format. Discard images < ``pdf.min_embedded_px`` (logos/spacers).

Output is a :class:`PdfResult` carrying text, rendered-page PNG bytes, and
embedded-image records. Corrupt PDFs raise :class:`PdfError` cleanly so the
pipeline can route to ``REVIEW`` with ``pipeline_error:pdf``.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import List, Optional

import fitz  # PyMuPDF

from quote_intake.config import PdfSettings

log = logging.getLogger(__name__)


class PdfError(Exception):
    """Raised when a PDF cannot be processed (corrupt/truncated)."""


@dataclass
class EmbeddedImage:
    """An image extracted from inside a PDF (SPEC §6.2)."""

    source_pdf: str
    page: int  # 1-based
    xref: int
    bbox: Optional[List[float]]
    width: int
    height: int
    format: str  # e.g. "jpeg", "png"
    image_bytes: bytes
    smask_bytes: Optional[bytes] = None  # soft mask, if present


@dataclass
class RenderedPage:
    """A PDF page rendered to PNG bytes."""

    source_pdf: str
    page: int  # 1-based
    width: int
    height: int
    png_bytes: bytes


@dataclass
class PdfResult:
    """Full output of processing one PDF."""

    source_pdf: str
    pages_text: List[str] = field(default_factory=list)  # 1-indexed by position
    rendered_pages: List[RenderedPage] = field(default_factory=list)
    embedded_images: List[EmbeddedImage] = field(default_factory=list)
    page_cap_exceeded: bool = False
    total_pages: int = 0


# --- Rendering helpers -----------------------------------------------------


def _dpi_to_zoom(dpi: int) -> float:
    # PyMuPDF default is 72 DPI; zoom = target / 72.
    return dpi / 72.0


def _render_page(page: "fitz.Page", zoom: float) -> bytes:
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    return pix.tobytes("png")


# --- Embedded image extraction --------------------------------------------


def _extract_embedded(
    doc: "fitz.Document",
    source_pdf: str,
    min_px: int,
) -> List[EmbeddedImage]:
    out: List[EmbeddedImage] = []
    seen_xrefs: set[int] = set()
    for page_index in range(len(doc)):
        page = doc[page_index]
        page_no = page_index + 1
        try:
            images = page.get_images(full=True)
        except Exception:
            log.info("pdf %s page %d: get_images failed", source_pdf, page_no)
            continue
        for img_info in images:
            xref = img_info[0]
            if xref in seen_xrefs:
                # same image reused across pages; record once
                continue
            seen_xrefs.add(xref)
            try:
                extracted = doc.extract_image(xref)
            except Exception:
                log.info("pdf %s xref %d: extract_image failed", source_pdf, xref)
                continue
            width = extracted.get("width", 0) or 0
            height = extracted.get("height", 0) or 0
            if width < min_px or height < min_px:
                log.debug("pdf %s xref %d: discarding %dx%d (<%d)",
                          source_pdf, xref, width, height, min_px)
                continue
            fmt = extracted.get("ext", "") or "unknown"
            img_bytes = extracted.get("image", b"") or b""
            smask = extracted.get("smask")
            # bounding box: best effort via page.get_image_bbox
            bbox: Optional[List[float]] = None
            try:
                b = page.get_image_bbox(img_info)
                if b and not math.isnan(b.x0):
                    bbox = [b.x0, b.y0, b.x1, b.y1]
            except Exception:
                bbox = None
            out.append(EmbeddedImage(
                source_pdf=source_pdf,
                page=page_no,
                xref=xref,
                bbox=bbox,
                width=width,
                height=height,
                format=fmt,
                image_bytes=img_bytes,
                smask_bytes=smask,
            ))
    return out


# --- Main entry point ------------------------------------------------------


def process_pdf(
    content: bytes,
    source_pdf: str,
    settings: PdfSettings,
) -> PdfResult:
    """Process one PDF's bytes into a :class:`PdfResult`.

    Raises :class:`PdfError` on corrupt/truncated input.
    """
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        # DECISION: corrupt/truncated PDF -> PdfError; pipeline routes to REVIEW.
        raise PdfError(f"open_failed:{exc}") from exc

    if doc.is_encrypted:
        # try empty password; if still locked, treat as error
        try:
            if not doc.authenticate(""):
                raise PdfError("encrypted_pdf")
        except PdfError:
            raise
        except Exception as exc:
            raise PdfError(f"encrypted_pdf:{exc}") from exc

    total_pages = len(doc)
    result = PdfResult(source_pdf=source_pdf, total_pages=total_pages)
    cap = settings.max_pages
    zoom = _dpi_to_zoom(settings.render_dpi)

    pages_to_render = min(total_pages, cap)
    if total_pages > cap:
        result.page_cap_exceeded = True

    for i in range(total_pages):
        page = doc[i]
        page_no = i + 1
        # text layer for every page
        try:
            txt = page.get_text("text") or ""
        except Exception:
            txt = ""
        result.pages_text.append(txt)

        # render only up to the cap
        if i < pages_to_render:
            try:
                png = _render_page(page, zoom)
                rect = page.rect
                result.rendered_pages.append(RenderedPage(
                    source_pdf=source_pdf,
                    page=page_no,
                    width=int(rect.width * zoom),
                    height=int(rect.height * zoom),
                    png_bytes=png,
                ))
            except Exception as exc:
                log.info("pdf %s page %d: render failed: %s", source_pdf, page_no, exc)

    # embedded images
    result.embedded_images = _extract_embedded(doc, source_pdf, settings.min_embedded_px)

    doc.close()
    return result
