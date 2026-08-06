"""Unit tests for quote_intake.templater (SPEC §13.1)."""

import json
from pathlib import Path

import pytest
from docx import Document

from quote_intake.config import load_settings
from quote_intake.models import (
    Address, Company, Contact, EscalationSignal, ExtractedField,
    PhotoAssessment, QuoteRequest, RequesterType, Route, RoutingDecision,
    RoomType, Severity, Source, Urgency,
)
from quote_intake.templater import (
    build_private_quote_request, build_simpro_stub, generate_quote, quote_ref,
)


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


# --- draft PrivateQuoteRequest payload (FIX_TASKS task 5) -------------------


@pytest.fixture
def pm_q_with_tenant() -> QuoteRequest:
    return QuoteRequest(
        email_id="abcdef1234567890",
        requester_type=ef(RequesterType.PROPERTY_MANAGER, Source.EMAIL_BODY, "pm"),
        requester=Contact(
            name=ef("Sarah PM"),
            phone=ef(None, Source.ABSENT),
            email=ef("pm@acme.com.au"),
        ),
        secondary_contacts=[Contact(
            name=ef("Bob Tenant"),
            phone=ef("0488 999 000"),
            email=ef("bob.tenant@email.com"),
        )],
        company=Company(name=ef("Acme Property Management")),
        property_address=Address(
            street=ef("5 Gumleaf Way"), suburb=ef("Indooroopilly"),
            state=ef("QLD"), postcode=ef("4068"),
        ),
        rooms_claimed=[ef(RoomType.BATHROOM)],
        photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            severity_guess=Severity.MODERATE),
        ],
        escalation_signals=[EscalationSignal.WATER_DAMAGE],
        urgency=ef(Urgency.THIS_WEEK),
        model_confidence_single_room=0.82,
    )


def _decision(route: Route, reasons: list[str]) -> RoutingDecision:
    return RoutingDecision(route=route, checks={}, review_reasons=reasons,
                           shadow_mode=True)


class TestPrivateQuoteRequest:
    def test_payload_written_by_generate_quote(self, tmp_path, cfg, sample_q):
        generate_quote(sample_q, tmp_path, cfg,
                       decision=_decision(Route.AUTO_PUSH, []))
        p = tmp_path / "private_quote_request.json"
        assert p.exists()
        payload = json.loads(p.read_text())
        assert payload["firstName"] == "Jane"
        assert payload["lastName"] == "Smith"
        assert payload["email"] == "jane@x.com.au"
        assert payload["phone"] == "0412 345 678"
        assert payload["streetAddress"] == "12 Main St"
        assert payload["suburb"] == "Toowong"
        assert payload["state"] == "QLD"
        assert payload["postcode"] == "4066"
        assert payload["role"] == "owner"
        assert payload["visibleMould"] is True
        assert payload["requestId"] == "abcdef1234567890"
        assert payload["photoPaths"] == []

    def test_extra_notes_begins_with_routing_decision(self, cfg, sample_q):
        d = _decision(Route.REVIEW, ["room_count_ambiguous"])
        pqr = build_private_quote_request(sample_q, cfg, d)
        assert pqr["extraNotes"].startswith("Automated intake - route: REVIEW")
        assert "confidence single-room: 0.95" in pqr["extraNotes"]
        assert "reasons: room_count_ambiguous" in pqr["extraNotes"]

    def test_extra_notes_no_reasons_clause_when_empty(self, cfg, sample_q):
        d = _decision(Route.AUTO_PUSH, [])
        pqr = build_private_quote_request(sample_q, cfg, d)
        assert "route: AUTO_PUSH" in pqr["extraNotes"]
        assert "reasons: none" in pqr["extraNotes"]

    def test_role_defaults_owner_for_unknown(self, cfg):
        q = QuoteRequest(email_id="id1234567890abcd",
                         requester_type=ef(None, Source.ABSENT))
        pqr = build_private_quote_request(q, cfg)
        assert pqr["role"] == "owner"

    def test_pm_role_and_tenant_contacts(self, cfg, pm_q_with_tenant):
        pqr = build_private_quote_request(pm_q_with_tenant, cfg)
        assert pqr["role"] == "property_manager"
        assert pqr["companyName"] == "Acme Property Management"
        assert len(pqr["tenantContacts"]) == 1
        assert pqr["tenantContacts"][0]["name"] == "Bob Tenant"
        assert pqr["tenantContacts"][0]["phone"] == "0488 999 000"
        # PM role does not emit pmContacts from secondary_contacts
        assert pqr["pmContacts"] == []

    def test_visible_mould_false_when_no_mouldy_photos(self, cfg, sample_q):
        q = sample_q.model_copy(deep=True)
        q.photo_assessment = [
            PhotoAssessment(image_hash="h1", mould_visible=False),
        ]
        pqr = build_private_quote_request(q, cfg)
        assert pqr["visibleMould"] is False

    def test_rooms_mapped_from_claimed_with_water_leak(self, cfg,
                                                       pm_q_with_tenant):
        pqr = build_private_quote_request(pm_q_with_tenant, cfg)
        assert pqr["rooms"] == [{"roomType": "bathroom", "locations": [],
                                 "hasWaterLeak": True}]
        assert pqr["recentLeaks"] is True
        assert pqr["smellInOtherRooms"] is False  # no spreading_language

    def test_pre1980_mapped(self, cfg, sample_q):
        q = sample_q.model_copy(deep=True)
        q.pre_1980 = ef(True, Source.EMAIL_BODY, "1965")
        pqr = build_private_quote_request(q, cfg)
        assert pqr["pre1980"] is True
        q2 = sample_q.model_copy(deep=True)
        q2.pre_1980 = ef(None, Source.ABSENT)
        assert build_private_quote_request(q2, cfg)["pre1980"] is False

    def test_urgency_mapped(self, cfg, sample_q):
        pqr = build_private_quote_request(sample_q, cfg)
        assert pqr["urgency"] == "asap"

    def test_mapping_error_never_raises(self, cfg, tmp_path, monkeypatch,
                                        sample_q):
        """FIX_TASKS task 5: a mapping error must omit the file, not fail the
        pipeline. generate_quote swallows build_private_quote_request errors."""
        from quote_intake import templater as tmod

        def boom(qr, settings, decision=None):
            raise RuntimeError("mapping broke")
        monkeypatch.setattr(tmod, "build_private_quote_request", boom)
        # generate_quote must not raise even though the payload builder does
        generate_quote(sample_q, tmp_path, cfg, _decision(Route.AUTO_PUSH, []))
        # quote.docx + simpro_stub.json still written; payload omitted
        assert (tmp_path / "quote.docx").exists()
        assert (tmp_path / "simpro_stub.json").exists()
        assert not (tmp_path / "private_quote_request.json").exists()
