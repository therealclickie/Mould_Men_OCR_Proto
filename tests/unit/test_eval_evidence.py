"""Tests for the eval harness evidence-grounding check (reviewer finding 5).

SC-3 / reviewer checklist #5: every non-absent field's evidence snippet must
appear in the actual source material, and the check must not be bypassable.
"""

from __future__ import annotations

from quote_intake.eval_harness import _verify_evidence
from quote_intake.models import (
    Address,
    Contact,
    ExtractedField,
    QuoteRequest,
    RequesterType,
    RoomType,
    Source,
    Urgency,
)


def _qr_with(**overides) -> QuoteRequest:
    base = dict(
        requester_type=ExtractedField(
            value=RequesterType.OWNER, source=Source.EMAIL_BODY, evidence="I'm the owner"),
        requester=Contact(
            name=ExtractedField(value="Jane Smith", source=Source.EMAIL_BODY,
                                evidence="Jane Smith"),
            phone=ExtractedField(value="0412 345 678", source=Source.EMAIL_BODY,
                                 evidence="0412 345 678"),
            email=ExtractedField(value="jane@x.com.au", source=Source.EMAIL_BODY,
                                 evidence="jane@x.com.au"),
        ),
        property_address=Address(
            street=ExtractedField(value="12 Main St", source=Source.EMAIL_BODY,
                                  evidence="12 Main St"),
            suburb=ExtractedField(value="Toowong", source=Source.EMAIL_BODY,
                                  evidence="Toowong"),
            state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                 evidence="QLD"),
            postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                    evidence="4066"),
        ),
        urgency=ExtractedField(value=Urgency.ASAP, source=Source.EMAIL_BODY,
                               evidence="ASAP"),
    )
    base.update(overides)
    return QuoteRequest(**base)


BODY = (
    "I'm the owner at 12 Main St, Toowong QLD 4066. Jane Smith, "
    "0412 345 678, jane@x.com.au. ASAP."
)


class TestEvidenceGrounding:
    def test_grounded_fields_no_violations(self):
        v = _verify_evidence(_qr_with(), BODY)
        assert v == []

    def test_empty_evidence_on_present_field_is_a_violation(self):
        # reviewer finding 5.1: the old `if not ev: return` let a hallucinated
        # non-absent field with evidence="" sail through. It must now flag it.
        q = _qr_with(requester=Contact(
            name=ExtractedField(value="Hal Hallucination", source=Source.EMAIL_BODY,
                                evidence=""),
            phone=ExtractedField(value="0412 345 678", source=Source.EMAIL_BODY,
                                 evidence="0412 345 678"),
            email=ExtractedField(value="jane@x.com.au", source=Source.EMAIL_BODY,
                                 evidence="jane@x.com.au"),
        ))
        v = _verify_evidence(q, BODY)
        assert any("empty evidence" in x for x in v)

    def test_snippet_not_in_body_is_a_violation(self):
        q = _qr_with(requester=Contact(
            name=ExtractedField(value="Jane Smith", source=Source.EMAIL_BODY,
                                evidence="a name that does not appear"),
            phone=ExtractedField(value="0412 345 678", source=Source.EMAIL_BODY,
                                 evidence="0412 345 678"),
            email=ExtractedField(value="jane@x.com.au", source=Source.EMAIL_BODY,
                                 evidence="jane@x.com.au"),
        ))
        v = _verify_evidence(q, BODY)
        assert any("not in source" in x for x in v)

    def test_pdf_text_sourced_evidence_checked_against_pdf_text(self):
        # reviewer finding 5.3: pdf_text evidence was checked against the email
        # body only and always failed. It must now check against the PDF text.
        q = _qr_with(property_address=Address(
            street=ExtractedField(value="PDF Street", source=Source.PDF_TEXT,
                                  evidence="PDF Street"),
            suburb=ExtractedField(value="Toowong", source=Source.EMAIL_BODY,
                                  evidence="Toowong"),
            state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                 evidence="QLD"),
            postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                    evidence="4066"),
        ))
        # grounded against the PDF text -> no violation
        v_ok = _verify_evidence(q, BODY, pdf_text="the site at PDF Street is noted")
        assert v_ok == []
        # not in the PDF text -> violation
        v_bad = _verify_evidence(q, BODY, pdf_text="nothing relevant here")
        assert any("pdf evidence" in x for x in v_bad)

    def test_absent_fields_not_checked(self):
        q = _qr_with(requester=Contact(
            name=ExtractedField(value=None, source=Source.ABSENT, evidence=""),
            phone=ExtractedField(value=None, source=Source.ABSENT, evidence=""),
            email=ExtractedField(value=None, source=Source.ABSENT, evidence=""),
        ))
        v = _verify_evidence(q, BODY)
        assert v == []

    def test_photo_evidence_must_reference_an_image(self):
        # reviewer finding 5: "as shown in the photo" alone accepted any value.
        # Now photo evidence must carry a keyword AND a stored hash or index.
        q = _qr_with(property_address=Address(
            street=ExtractedField(value="12 Main St", source=Source.EMAIL_BODY,
                                  evidence="12 Main St"),
            suburb=ExtractedField(value="Toowong", source=Source.PHOTO,
                                  evidence="as shown in the photo"),  # no index/hash
            state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                 evidence="QLD"),
            postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                    evidence="4066"),
        ))
        v = _verify_evidence(q, BODY, stored_hashes=["abc123"])
        assert any("references no stored image" in x for x in v)

    def test_photo_evidence_with_stored_hash_passes(self):
        q = _qr_with(property_address=Address(
            street=ExtractedField(value="12 Main St", source=Source.EMAIL_BODY,
                                  evidence="12 Main St"),
            suburb=ExtractedField(value="Toowong", source=Source.PHOTO,
                                  evidence="photo abc123 shows suburb"),
            state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                 evidence="QLD"),
            postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                    evidence="4066"),
        ))
        v = _verify_evidence(q, BODY, stored_hashes=["abc123"])
        assert v == []

    def test_photo_evidence_with_image_index_passes(self):
        q = _qr_with(property_address=Address(
            street=ExtractedField(value="12 Main St", source=Source.EMAIL_BODY,
                                  evidence="12 Main St"),
            suburb=ExtractedField(value="Toowong", source=Source.PHOTO,
                                  evidence="attachment photo 2"),
            state=ExtractedField(value="QLD", source=Source.EMAIL_BODY,
                                 evidence="QLD"),
            postcode=ExtractedField(value="4066", source=Source.EMAIL_BODY,
                                    evidence="4066"),
        ))
        v = _verify_evidence(q, BODY, stored_hashes=[])
        assert v == []
