"""Unit tests for quote_intake.models."""

import pytest

from quote_intake.models import (
    Address,
    Contact,
    DecisionRecord,
    EscalationSignal,
    ExtractedField,
    ImageAsset,
    ImageRole,
    PhotoAssessment,
    ParsedEmail,
    QuoteRequest,
    RequesterType,
    Route,
    RoutingDecision,
    ServiceZone,
    Source,
    Urgency,
)


def make_ef(value, source=Source.EMAIL_BODY, evidence="snippet"):
    return ExtractedField(value=value, source=source, evidence=evidence)


# --- ExtractedField --------------------------------------------------------


class TestExtractedField:
    def test_absent_default(self):
        ef = ExtractedField()
        assert ef.value is None
        assert ef.source == Source.ABSENT
        assert ef.evidence == ""
        assert ef.present is False

    def test_present_when_value_and_not_absent(self):
        ef = make_ef("Tom", Source.EMAIL_BODY, "Name: Tom")
        assert ef.present is True

    def test_not_present_when_value_but_absent(self):
        ef = ExtractedField(value="x", source=Source.ABSENT)
        assert ef.present is False

    def test_not_present_when_none(self):
        ef = ExtractedField(value=None, source=Source.EMAIL_BODY)
        assert ef.present is False

    def test_round_trip_json(self):
        ef = make_ef(42, Source.PDF_TEXT, "page 2")
        out = ef.model_dump_json()
        rt = ExtractedField[int].model_validate_json(out)
        assert rt.value == 42
        assert rt.source == Source.PDF_TEXT
        assert rt.evidence == "page 2"


# --- Address.is_complete ---------------------------------------------------


class TestAddress:
    def test_complete(self):
        a = Address(
            street=make_ef("12 Main St"),
            suburb=make_ef("Toowong"),
            state=make_ef("QLD"),
            postcode=make_ef("4066"),
        )
        assert a.is_complete() is True

    def test_incomplete_missing_postcode(self):
        a = Address(
            street=make_ef("12 Main St"),
            suburb=make_ef("Toowong"),
            state=make_ef("QLD"),
        )
        assert a.is_complete() is False

    def test_incomplete_when_absent(self):
        a = Address(
            street=make_ef("12 Main St"),
            suburb=make_ef("Toowong"),
            state=make_ef("QLD"),
            postcode=ExtractedField(value="4066", source=Source.ABSENT),
        )
        assert a.is_complete() is False

    def test_unit_optional(self):
        a = Address(
            street=make_ef("12 Main St"),
            unit=ExtractedField(),  # absent unit is fine
            suburb=make_ef("Toowong"),
            state=make_ef("QLD"),
            postcode=make_ef("4066"),
        )
        assert a.is_complete() is True


# --- QuoteRequest ----------------------------------------------------------


class TestQuoteRequest:
    def test_defaults(self):
        q = QuoteRequest()
        assert q.email_id == ""
        assert q.service_zone == ServiceZone.UNKNOWN
        assert q.rooms_claimed == []
        assert q.escalation_signals == []
        assert q.model_confidence_single_room == 0.0
        assert q.requester.name.present is False
        assert q.property_address.is_complete() is False

    def test_round_trip_json_preserves_enums(self):
        q = QuoteRequest(
            email_id="abc123",
            requester_type=make_ef(RequesterType.OWNER, Source.EMAIL_BODY, "I own"),
            service_zone=ServiceZone.SEQ,
            urgency=make_ef(Urgency.ASAP, Source.EMAIL_BODY, "urgent"),
            escalation_signals=[EscalationSignal.SUBFLOOR_OR_CAVITY],
            room_count_stated=make_ef(1, Source.EMAIL_BODY, "one room"),
            model_confidence_single_room=0.9,
        )
        js = q.model_dump_json()
        rt = QuoteRequest.model_validate_json(js)
        assert rt.email_id == "abc123"
        assert rt.requester_type.value == RequesterType.OWNER
        assert rt.service_zone == ServiceZone.SEQ
        assert rt.urgency.value == Urgency.ASAP
        assert rt.escalation_signals == [EscalationSignal.SUBFLOOR_OR_CAVITY]
        assert rt.room_count_stated.value == 1
        assert rt.model_confidence_single_room == 0.9


class TestRangeValidation:
    """reviewer finding 10: model_confidence_single_room must be 0–1 and room
    counts non-negative (SPEC §6.4 — schema-validated extraction)."""

    def test_confidence_above_one_rejected(self):

        with pytest.raises(Exception):
            QuoteRequest(model_confidence_single_room=1.5)

    def test_confidence_below_zero_rejected(self):

        with pytest.raises(Exception):
            QuoteRequest(model_confidence_single_room=-0.1)

    def test_confidence_at_bounds_accepted(self):
        assert QuoteRequest(model_confidence_single_room=0.0).model_confidence_single_room == 0.0
        assert QuoteRequest(model_confidence_single_room=1.0).model_confidence_single_room == 1.0

    def test_negative_room_count_stated_rejected(self):

        with pytest.raises(Exception):
            QuoteRequest(room_count_stated=make_ef(-1, Source.EMAIL_BODY, "x"))

    def test_negative_room_count_assessed_rejected(self):

        with pytest.raises(Exception):
            QuoteRequest(room_count_assessed=make_ef(-2, Source.PHOTO, "x"))

    def test_null_room_counts_accepted(self):
        # absent/null counts must still validate (they are legitimately unknown)
        q = QuoteRequest(
            room_count_stated=ExtractedField(value=None, source=Source.ABSENT),
            room_count_assessed=ExtractedField(value=None, source=Source.ABSENT),
        )
        assert q.room_count_stated.value is None
        assert q.room_count_assessed.value is None


# --- RoutingDecision / DecisionRecord --------------------------------------


class TestRouting:
    def test_auto_push_decision(self):
        d = RoutingDecision(
            route=Route.AUTO_PUSH,
            checks={f"C{i}": True for i in range(1, 9)},
            shadow_mode=True,
        )
        assert d.route == Route.AUTO_PUSH
        assert d.review_reasons == []
        assert all(d.checks.values())

    def test_review_with_reasons(self):
        d = RoutingDecision(
            route=Route.REVIEW,
            checks={"C1": False, "C2": True, "C3": True, "C4": True,
                    "C5": True, "C6": True, "C7": True, "C8": True},
            review_reasons=["room_count_not_one"],
        )
        assert d.route == Route.REVIEW
        assert d.review_reasons == ["room_count_not_one"]

    def test_decision_record_round_trip(self):
        r = DecisionRecord(
            ts="2026-01-01T00:00:00Z",
            email_id="abc",
            route=Route.REVIEW,
            shadow_mode=True,
            checks={"C1": True},
            review_reasons=["x"],
            model_confidence_single_room=0.5,
            room_count_stated=1,
            room_count_assessed=2,
            extractor="fake",
        )
        js = r.model_dump_json()
        rt = DecisionRecord.model_validate_json(js)
        assert rt.route == Route.REVIEW
        assert rt.room_count_stated == 1


# --- ImageAsset / ParsedEmail ---------------------------------------------


class TestImageAndEmail:
    def test_image_asset_defaults(self):
        a = ImageAsset(hash="deadbeef", role=ImageRole.ATTACHMENT)
        assert a.hash == "deadbeef"
        assert a.role == ImageRole.ATTACHMENT
        assert a.page is None
        assert a.xref is None

    def test_parsed_email_defaults(self):
        e = ParsedEmail(email_id="abc")
        assert e.attachments == []
        assert e.parse_error is None
        assert e.raw_bytes == b""

    def test_parsed_email_with_error(self):
        e = ParsedEmail(email_id="abc", parse_error="malformed")
        assert e.parse_error == "malformed"


# --- PhotoAssessment -------------------------------------------------------


class TestPhotoAssessment:
    def test_defaults(self):
        p = PhotoAssessment(image_hash="h")
        assert p.image_hash == "h"
        assert p.mould_visible is False
        assert p.room_type_guess.present is False
