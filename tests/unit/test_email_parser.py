"""Unit tests for quote_intake.email_parser (SPEC §13.1)."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from quote_intake.email_parser import parse_eml
from quote_intake.models import ParsedEmail
from tests.eml_builder import build_eml, png_bytes, heic_bytes, jpeg_bytes


@pytest.fixture
def write_eml(tmp_path):
    """Returns a function that writes an .eml and returns its path."""
    def _write(raw: bytes, name: str = "test.eml") -> Path:
        p = tmp_path / name
        p.write_bytes(raw)
        return p
    return _write


# --- multipart / plain body -----------------------------------------------


class TestParseBasic:
    def test_multipart_plain_body_and_attachments(self, write_eml):
        raw = build_eml(
            subject="Mould in bathroom",
            from_addr="Jane Smith <jane@example.com.au>",
            body_text="Hi, I have mould in my bathroom at 12 Main St, Toowong QLD 4066. "
                      "Ph 0412 345 678. It's one room. Please help urgently.",
            attachments=[("bath1.png", "image/png", png_bytes(200, 200))],
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert e.subject == "Mould in bathroom"
        assert "jane@example.com.au" in e.from_addr
        assert "Main St" in e.body_text
        assert "0412 345 678" in e.body_text
        assert len(e.attachments) == 1
        assert e.attachments[0].filename == "bath1.png"
        assert e.email_id and len(e.email_id) == 16

    def test_email_id_is_sha256_first16(self, write_eml, tmp_path):
        import hashlib
        raw = build_eml(subject="x", from_addr="a@b.com", body_text="hi")
        p = write_eml(raw)
        e = parse_eml(p)
        assert e.email_id == hashlib.sha256(raw).hexdigest()[:16]

    def test_email_id_stable_for_same_bytes(self, write_eml):
        raw = build_eml(subject="x", from_addr="a@b.com", body_text="hi")
        e1 = parse_eml(write_eml(raw, "a.eml"))
        e2 = parse_eml(write_eml(raw, "b.eml"))
        assert e1.email_id == e2.email_id


# --- From-header identity split (FIX_TASKS task 4) --------------------------


class TestFromHeaderSplit:
    def test_display_name_and_email_split(self, write_eml):
        raw = build_eml(
            subject="x",
            from_addr="Jane Smith <jane@example.com.au>",
            body_text="hi",
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert e.from_display_name == "Jane Smith"
        assert e.from_email == "jane@example.com.au"
        # full header still preserved
        assert "jane@example.com.au" in e.from_addr

    def test_bare_address_no_display_name(self, write_eml):
        raw = build_eml(subject="x", from_addr="jane@example.com.au",
                        body_text="hi")
        e = parse_eml(write_eml(raw))
        assert e.from_display_name == ""
        assert e.from_email == "jane@example.com.au"

    def test_quoted_display_name(self, write_eml):
        raw = build_eml(
            subject="x",
            from_addr='"Smith, Jane" <jane@example.com.au>',
            body_text="hi",
        )
        e = parse_eml(write_eml(raw))
        # parseaddr handles quoted display names with commas
        assert "Jane" in e.from_display_name
        assert e.from_email == "jane@example.com.au"

    def test_empty_from_header(self, write_eml):
        # build_eml always sets a From; construct a minimal msg directly
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["Subject"] = "x"
        # no From header
        msg.set_content("hi")
        e = parse_eml(write_eml(bytes(msg)))
        assert e.from_display_name == ""
        assert e.from_email == ""


# --- HTML-only body --------------------------------------------------------


class TestHtmlBody:
    def test_html_only_body_stripped(self, write_eml):
        raw = build_eml(
            subject="Test",
            from_addr="a@b.com",
            body_html="<html><body><p>Hello <b>world</b></p><br/><p>Line2</p></body></html>",
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert "Hello" in e.body_text
        assert "world" in e.body_text
        assert "Line2" in e.body_text
        assert "<p>" not in e.body_text
        assert "<b>" not in e.body_text

    def test_multipart_alt_prefers_plain(self, write_eml):
        raw = build_eml(
            subject="t",
            from_addr="a@b.com",
            body_text="PLAIN VERSION",
            body_html="<p>HTML VERSION</p>",
        )
        e = parse_eml(write_eml(raw))
        assert "PLAIN VERSION" in e.body_text
        assert "HTML VERSION" not in e.body_text


# --- HEIC attachment -------------------------------------------------------


class TestHeicAttachment:
    def test_heic_attachment_collected(self, write_eml):
        raw = build_eml(
            subject="HEIC photos",
            from_addr="a@b.com",
            body_text="see attached HEIC",
            attachments=[("photo.heic", "image/heic", heic_bytes(80, 80))],
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert len(e.attachments) == 1
        assert e.attachments[0].filename == "photo.heic"
        assert len(e.attachments[0].content) > 0


# --- unsupported attachment skipped ----------------------------------------


class TestUnsupportedAttachment:
    def test_docx_skipped(self, write_eml):
        raw = build_eml(
            subject="doc",
            from_addr="a@b.com",
            body_text="see doc",
            attachments=[("report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04fake")],
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert len(e.attachments) == 0  # docx unsupported -> skipped

    def test_zip_skipped(self, write_eml):
        raw = build_eml(
            subject="zip",
            from_addr="a@b.com",
            body_text="see zip",
            attachments=[("photos.zip", "application/zip", b"PK\x03\x04fake")],
        )
        e = parse_eml(write_eml(raw))
        assert len(e.attachments) == 0

    def test_mixed_supported_and_unsupported(self, write_eml):
        raw = build_eml(
            subject="mix",
            from_addr="a@b.com",
            body_text="mix",
            attachments=[
                ("bath.png", "image/png", png_bytes(100, 100)),
                ("notes.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"fake"),
                ("bath2.jpg", "image/jpeg", jpeg_bytes(100, 100)),
            ],
        )
        e = parse_eml(write_eml(raw))
        names = [a.filename for a in e.attachments]
        assert "bath.png" in names
        assert "bath2.jpg" in names
        assert "notes.docx" not in names
        assert len(e.attachments) == 2


# --- malformed .eml -> parse_error -----------------------------------------


class TestMalformed:
    def test_garbage_bytes_parse_error(self, write_eml):
        e = parse_eml(write_eml(b"this is not an email at all \x00\x01\x02"))
        assert e.parse_error is not None
        assert e.parse_error.startswith("parse_error")

    def test_empty_file_parse_error(self, tmp_path):
        p = tmp_path / "empty.eml"
        p.write_bytes(b"")
        e = parse_eml(p)
        assert e.parse_error is not None

    def test_missing_file_does_not_raise(self, tmp_path):
        # unreadable/missing path must not raise to caller
        e = parse_eml(tmp_path / "does_not_exist.eml")
        assert e.parse_error is not None
        assert e.parse_error.startswith("read_error") or e.parse_error.startswith("parse_error")

    def test_parse_error_never_auto_push(self, write_eml):
        # The parser doesn't route, but a parse_error must be present so the
        # pipeline routes to REVIEW (SPEC §6.1).
        e = parse_eml(write_eml(b"garbage\x00\x01"))
        assert e.parse_error is not None
        # a malformed email has no usable body/attachments
        assert e.body_text == "" or e.parse_error


# --- inline / undisposed image parts (reviewer finding 11) ------------------


def _msg_with_image_part(*, disposition, filename, cid=None):
    """A multipart message: text body + one image part with the given
    Content-Disposition (None = no disposition header)."""
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["Subject"] = "photos"
    msg["From"] = "a@b.com"
    msg.set_content("see photo")
    kwargs = {}
    if filename:
        kwargs["filename"] = filename
    if cid:
        kwargs["cid"] = cid
    if disposition:
        kwargs["disposition"] = disposition
    msg.add_attachment(jpeg_bytes(60, 60), maintype="image", subtype="jpeg",
                       **kwargs)
    return bytes(msg)


class TestInlineImageParts:
    """SPEC §2 goal 2 / SC-2: every email image must be collected, whatever
    its Content-Disposition (reviewer finding 11 — inline photos are how
    phone mail clients commonly embed them)."""

    def test_inline_image_collected(self, write_eml):
        raw = _msg_with_image_part(disposition="inline",
                                   filename="IMG_1.jpg", cid="<i1@phone>")
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert [a.filename for a in e.attachments] == ["IMG_1.jpg"]
        assert e.failed_image_parts == []

    def test_no_disposition_image_collected(self, write_eml):
        raw = _msg_with_image_part(disposition=None, filename="IMG_2.jpg")
        e = parse_eml(write_eml(raw))
        assert [a.filename for a in e.attachments] == ["IMG_2.jpg"]

    def test_filename_less_inline_image_gets_cid_derived_name(self, write_eml):
        raw = _msg_with_image_part(disposition="inline", filename=None,
                                   cid="<photo9@phone>")
        e = parse_eml(write_eml(raw))
        assert len(e.attachments) == 1
        name = e.attachments[0].filename
        assert name.startswith("photo9"), name
        assert name.endswith(".jpg"), name

    def test_filename_less_no_cid_image_gets_index_name(self, write_eml):
        raw = _msg_with_image_part(disposition=None, filename=None)
        e = parse_eml(write_eml(raw))
        assert len(e.attachments) == 1
        assert e.attachments[0].filename == "inline_image_1.jpg"

    def test_a19_fixture_both_photos_collected(self):
        """The a19 reviewer fixture carries one attachment-disposition photo
        and one inline photo; both must be in the parsed attachment set."""
        a19 = (Path(__file__).resolve().parents[1] / "fixtures" / "adversarial"
               / "a19_inline_second_photo.eml")
        e = parse_eml(a19)
        assert e.parse_error is None
        names = sorted(a.filename for a in e.attachments)
        assert names == ["IMG_4402.jpg", "bathroom_window.jpg"]
        assert e.failed_image_parts == []

    def test_undecodable_image_part_recorded_not_dropped(self):
        """An image part whose payload cannot be decoded must be recorded in
        failed_image_parts so the pipeline forces REVIEW — never silently
        dropped (reviewer findings 5 + 11)."""
        from quote_intake.email_parser import _collect_attachments

        class BoomPart:
            def is_multipart(self):
                return False

            def get_content_disposition(self):
                return "inline"

            def get_filename(self):
                return "broken.jpg"

            def get_content_type(self):
                return "image/jpeg"

            def get(self, name, default=None):
                return default

            def get_payload(self, decode=False):
                raise ValueError("undecodable transfer encoding")

        class FakeMsg:
            def walk(self):
                return iter([BoomPart()])

        atts, skipped, failed = _collect_attachments(FakeMsg())
        assert atts == []
        assert failed == ["broken.jpg"]

    def test_body_text_unaffected_by_inline_image(self, write_eml):
        raw = _msg_with_image_part(disposition="inline",
                                   filename="IMG_3.jpg", cid="<i3@phone>")
        e = parse_eml(write_eml(raw))
        assert "see photo" in e.body_text


# --- no attachments --------------------------------------------------------


class TestNoAttachments:
    def test_text_only_email(self, write_eml):
        raw = build_eml(
            subject="just text",
            from_addr="a@b.com",
            body_text="no attachments here",
        )
        e = parse_eml(write_eml(raw))
        assert e.parse_error is None
        assert e.attachments == []
        assert "no attachments" in e.body_text
