"""Unit tests for quote_intake.pdf_processor (SPEC §13.1)."""

import pytest

from quote_intake.config import PdfSettings
from quote_intake.pdf_processor import (
    PdfError,
    process_pdf,
)
from tests.pdf_builder import (
    corrupt_pdf,
    image_only_pdf,
    multi_page_pdf,
    pdf_with_embedded_images,
    text_pdf,
)


@pytest.fixture
def settings() -> PdfSettings:
    return PdfSettings(render_dpi=150, max_pages=15, min_embedded_px=64)


# --- text-layer PDF --------------------------------------------------------


class TestTextLayer:
    def test_text_layer_extracted(self, settings):
        pdf = text_pdf("Mould in the bathroom at 12 Main St")
        r = process_pdf(pdf, "doc.pdf", settings)
        assert r.total_pages == 1
        assert len(r.pages_text) == 1
        assert "Mould in the bathroom" in r.pages_text[0]

    def test_multi_page_text(self, settings):
        pdf = multi_page_pdf(3)
        r = process_pdf(pdf, "doc.pdf", settings)
        assert r.total_pages == 3
        assert len(r.pages_text) == 3
        assert "Page 1 of 3" in r.pages_text[0]
        assert "Page 3 of 3" in r.pages_text[2]


# --- rendered pages --------------------------------------------------------


class TestRenderedPages:
    def test_rendered_page_png(self, settings):
        pdf = text_pdf("hello")
        r = process_pdf(pdf, "doc.pdf", settings)
        assert len(r.rendered_pages) == 1
        rp = r.rendered_pages[0]
        assert rp.source_pdf == "doc.pdf"
        assert rp.page == 1
        assert rp.width > 0 and rp.height > 0
        # PNG signature
        assert rp.png_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    def test_dpi_affects_dimensions(self):
        pdf = text_pdf("hi")
        low = process_pdf(pdf, "d.pdf", PdfSettings(render_dpi=72, max_pages=15, min_embedded_px=64))
        high = process_pdf(pdf, "d.pdf", PdfSettings(render_dpi=300, max_pages=15, min_embedded_px=64))
        assert high.rendered_pages[0].width > low.rendered_pages[0].width

    def test_image_only_pdf_renders(self, settings):
        # scanned/image-only PDF: no text layer but rendered page is usable
        pdf = image_only_pdf()
        r = process_pdf(pdf, "scan.pdf", settings)
        assert len(r.rendered_pages) == 1
        assert r.rendered_pages[0].png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        # text layer is empty (image-only)
        assert r.pages_text[0].strip() == ""


# --- embedded images -------------------------------------------------------


class TestEmbeddedImages:
    def test_embedded_images_extracted(self, settings):
        pdf = pdf_with_embedded_images()
        r = process_pdf(pdf, "doc.pdf", settings)
        # pdf_builder inserts 2 images (200x200 and 120x120)
        assert len(r.embedded_images) >= 2
        for img in r.embedded_images:
            assert img.width >= 64
            assert img.height >= 64
            assert img.xref > 0
            assert img.page == 1
            assert img.source_pdf == "doc.pdf"
            assert len(img.image_bytes) > 0
            assert img.format

    def test_embedded_image_bbox(self, settings):
        pdf = pdf_with_embedded_images()
        r = process_pdf(pdf, "doc.pdf", settings)
        # at least one embedded image should have a recoverable bbox
        # (PyMuPDF can compute bbox for images inserted via Rect)
        bboxes = [img.bbox for img in r.embedded_images if img.bbox is not None]
        assert len(bboxes) >= 1

    def test_sub64px_discarded(self, settings):
        # insert a tiny 30x30 image which should be discarded (< 64)
        from tests.pdf_builder import _solid_png
        tiny = _solid_png(30, 30)
        big = _solid_png(200, 200)
        pdf = pdf_with_embedded_images([big, tiny])
        r = process_pdf(pdf, "doc.pdf", settings)
        for img in r.embedded_images:
            assert img.width >= 64 and img.height >= 64

    def test_no_embedded_images_in_text_pdf(self, settings):
        pdf = text_pdf("just text")
        r = process_pdf(pdf, "doc.pdf", settings)
        assert r.embedded_images == []


# --- page cap --------------------------------------------------------------


class TestPageCap:
    def test_page_cap_exceeded_flag(self):
        settings = PdfSettings(render_dpi=150, max_pages=3, min_embedded_px=64)
        pdf = multi_page_pdf(5)
        r = process_pdf(pdf, "doc.pdf", settings)
        assert r.total_pages == 5
        assert r.page_cap_exceeded is True
        # only 3 rendered
        assert len(r.rendered_pages) == 3
        # text layer still extracted for all pages
        assert len(r.pages_text) == 5

    def test_under_cap_no_flag(self, settings):
        pdf = multi_page_pdf(2)
        r = process_pdf(pdf, "doc.pdf", settings)
        assert r.page_cap_exceeded is False
        assert len(r.rendered_pages) == 2


# --- corrupt PDF -----------------------------------------------------------


class TestCorruptPdf:
    def test_corrupt_raises_pdf_error(self, settings):
        with pytest.raises(PdfError):
            process_pdf(corrupt_pdf(), "bad.pdf", settings)

    def test_empty_bytes_raises_pdf_error(self, settings):
        with pytest.raises(PdfError):
            process_pdf(b"", "empty.pdf", settings)
