"""Unit tests for quote_intake.templater (SPEC §13.1)."""

import json
from pathlib import Path

import pytest
from docx import Document

from quote_intake.config import load_settings
from quote_intake.models import (
    Address, Contact, ExtractedField, PhotoAssessment, QuoteRequest,
    RequesterType, RoomType, Severity, Source, Urgency,
)
from quote_intake.templater import build_simpro_stub, generate_quote, quote_ref


def ef(value, source=Source.EMAIL_BODY, evidence="ev"):
    return ExtractedField(value=value, source=source, evidence=evidence)


@pytest.fixture
def cfg():
    return load_settings()


@pytest.fixture
def sample_q() -> QuoteRequest:
    return QuoteRequest(
        email_id="abcdef1234567890",
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "owner"),
        requester=Contact(
            name=ef("Jane Smith"),
            phone=ef("0412 345 678"),
            email=ef("jane@x.com.au"),
        ),
        property_address=Address(
            street=ef("12 Main St"),
            suburb=ef("Toowong"),
            state=ef("QLD"),
            postcode=ef("4066"),
        ),
        rooms_claimed=[ef(RoomType.BATHROOM)],
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            severity_guess=Severity.MODERATE),
        ],
        urgency=ef(Urgency.ASAP),
        model_confidence_single_room=0.95,
    )


# --- quote reference format ------------------------------------------------


class TestQuoteRef:
    def test_format(self):
        assert quote_ref("abcdef1234567890") == "MM-abcdef12"

    def test_short_id(self):
        # only first 8 chars used
        assert quote_ref("12345678") == "MM-12345678"

    def test_id_in_stub(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        assert stub["quote"]["quote_reference"] == "MM-abcdef12"


# --- rate card lookup ------------------------------------------------------


class TestRateCard:
    def test_bathroom_moderate(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        # config.yaml: bathroom moderate 650
        assert stub["quote"]["total_ex_tax"] == 650.0

    def test_severity_from_photo(self, cfg):
        q = QuoteRequest(
            email_id="id1234567890abcd",
            rooms_claimed=[ef(RoomType.BEDROOM)],
            photo_assessment=[
                PhotoAssessment(image_hash="h", mould_visible=True,
                                severity_guess=Severity.HEAVY),
            ],
        )
        stub = build_simpro_stub(q, cfg)
        # bedroom heavy 900
        assert stub["quote"]["total_ex_tax"] == 900.0

    def test_unknown_room_falls_back(self, cfg):
        q = QuoteRequest(
            email_id="id1234567890abcd",
            rooms_claimed=[ef(RoomType.OTHER)],
            photo_assessment=[
                PhotoAssessment(image_hash="h", mould_visible=True,
                                severity_guess=Severity.LIGHT),
            ],
        )
        stub = build_simpro_stub(q, cfg)
        # other light 400
        assert stub["quote"]["total_ex_tax"] == 400.0

    def test_no_photos_defaults_moderate(self, cfg):
        q = QuoteRequest(
            email_id="id1234567890abcd",
            rooms_claimed=[ef(RoomType.KITCHEN)],
            photo_assessment=[],
        )
        stub = build_simpro_stub(q, cfg)
        # kitchen moderate 750
        assert stub["quote"]["total_ex_tax"] == 750.0


# --- GST arithmetic --------------------------------------------------------


class TestGst:
    def test_gst_calculation(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        ex = stub["quote"]["total_ex_tax"]
        gst = stub["quote"]["gst"]
        inc = stub["quote"]["total_inc_tax"]
        assert gst == round(ex * 0.10, 2)
        assert inc == round(ex + gst, 2)
        # bathroom moderate 650 -> gst 65.00 -> inc 715.00
        assert ex == 650.0
        assert gst == 65.0
        assert inc == 715.0

    def test_gst_rate_in_stub(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        assert stub["quote"]["gst_rate"] == 0.10


# --- simpro stub shape -----------------------------------------------------


class TestSimproStub:
    def test_shape(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        assert "customer" in stub
        assert "site" in stub
        assert "quote" in stub
        assert stub["customer"]["name"] == "Jane Smith"
        assert stub["site"]["postcode"] == "4066"
        assert stub["quote"]["sections"][0]["cost_centres"][0]["description"]

    def test_customer_type(self, cfg, sample_q):
        stub = build_simpro_stub(sample_q, cfg)
        assert stub["customer"]["type"] == "owner"


# --- merge-field population in docx ----------------------------------------


class TestDocxMerge:
    def test_docx_has_merge_fields_populated(self, tmp_path, cfg, sample_q):
        docx_path = generate_quote(sample_q, tmp_path, cfg)
        assert docx_path.exists()
        doc = Document(str(docx_path))
        text = "\n".join(p.text for p in doc.paragraphs)
        assert "MM-abcdef12" in text
        assert "Jane Smith" in text
        assert "12 Main St" in text
        assert "bathroom" in text
        assert "moderate" in text
        assert "$650.00" in text or "650.00" in text
        # no unreplaced placeholders
        assert "{{" not in text
        assert "}}" not in text

    def test_docx_and_stub_written(self, tmp_path, cfg, sample_q):
        generate_quote(sample_q, tmp_path, cfg)
        assert (tmp_path / "quote.docx").exists()
        assert (tmp_path / "simpro_stub.json").exists()
        stub = json.loads((tmp_path / "simpro_stub.json").read_text())
        assert stub["quote"]["quote_reference"] == "MM-abcdef12"

    def test_totals_in_docx(self, tmp_path, cfg, sample_q):
        generate_quote(sample_q, tmp_path, cfg)
        doc = Document(str(tmp_path / "quote.docx"))
        text = "\n".join(p.text for p in doc.paragraphs)
        # 650 ex, 65 gst, 715 inc
        assert "$650.00" in text
        assert "$65.00" in text
        assert "$715.00" in text
