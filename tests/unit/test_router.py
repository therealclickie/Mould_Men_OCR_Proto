"""Unit tests for quote_intake.router (SPEC §13.1).

Every check C1–C8 individually toggled via constructed QuoteRequest objects;
verify exact review_reasons; all-pass -> AUTO_PUSH; shadow-mode flag.
"""

from __future__ import annotations

import pytest

from quote_intake.config import Settings
from quote_intake.models import (
    Address,
    Contact,
    EscalationSignal,
    ExtractedField,
    PhotoAssessment,
    QuoteRequest,
    RequesterType,
    RoomType,
    Route,
    RoutingDecision,
    ServiceZone,
    Source,
    Urgency,
)
from quote_intake.router import route


def ef(value, source=Source.EMAIL_BODY, evidence="ev"):
    return ExtractedField(value=value, source=source, evidence=evidence)


@pytest.fixture
def cfg() -> Settings:
    return Settings()  # defaults: confidence_floor=0.85, shadow_mode=True


def _base_q(**overrides) -> QuoteRequest:
    """A QuoteRequest that passes ALL checks -> AUTO_PUSH baseline."""
    base = dict(
        email_id="baseline",
        requester_type=ef(RequesterType.OWNER, Source.EMAIL_BODY, "I'm the owner"),
        requester=Contact(
            name=ef("Jane Smith", Source.EMAIL_BODY, "Jane Smith"),
            phone=ef("0412 345 678", Source.EMAIL_BODY, "0412 345 678"),
            email=ef("jane@x.com.au", Source.EMAIL_BODY, "jane@x.com.au"),
        ),
        property_address=Address(
            street=ef("12 Main St", Source.EMAIL_BODY, "12 Main St"),
            suburb=ef("Toowong", Source.EMAIL_BODY, "Toowong"),
            state=ef("QLD", Source.EMAIL_BODY, "QLD"),
            postcode=ef("4066", Source.EMAIL_BODY, "4066"),
        ),
        service_zone=ServiceZone.SEQ,
        rooms_claimed=[ef(RoomType.BATHROOM, Source.EMAIL_BODY, "bathroom")],
        room_count_stated=ef(1, Source.EMAIL_BODY, "one bathroom"),
        photo_assessment=[
            PhotoAssessment(
                image_hash="h1",
                room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO, "photo 1"),
                mould_visible=True,
            )
        ],
        room_count_assessed=ef(1, Source.PHOTO, "one room seen"),
        escalation_signals=[],
        urgency=ef(Urgency.ASAP, Source.EMAIL_BODY, "urgent"),
        model_confidence_single_room=0.95,
    )
    base.update(overrides)
    return QuoteRequest(**base)


# --- all-pass baseline -----------------------------------------------------


class TestAllPass:
    def test_baseline_auto_push(self, cfg):
        d = route(_base_q(), [], cfg)
        assert d.route == Route.AUTO_PUSH
        assert d.review_reasons == []
        assert all(d.checks.values())

    def test_checks_dict_has_all_eight(self, cfg):
        d = route(_base_q(), [], cfg)
        for i in range(1, 9):
            assert f"C{i}" in d.checks
            assert d.checks[f"C{i}"] is True


# --- C1: single room stated ------------------------------------------------


class TestC1:
    def test_two_rooms_stated(self, cfg):
        q = _base_q(room_count_stated=ef(2, Source.EMAIL_BODY, "two rooms"),
                    rooms_claimed=[
                        ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)
                    ])
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C1"] is False
        assert "room_count_not_one" in d.review_reasons

    def test_stated_one_but_two_claimed(self, cfg):
        q = _base_q(room_count_stated=ef(1),
                    rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)])
        d = route(q, [], cfg)
        assert d.checks["C1"] is False
        assert "room_count_not_one" in d.review_reasons

    def test_stated_null(self, cfg):
        q = _base_q(room_count_stated=ef(None, Source.ABSENT),
                    rooms_claimed=[ef(RoomType.BATHROOM)])
        d = route(q, [], cfg)
        assert d.checks["C1"] is False


# --- C2: assessment agrees -------------------------------------------------


class TestC2:
    def test_assessed_two(self, cfg):
        q = _base_q(room_count_assessed=ef(2, Source.PHOTO, "two rooms in photos"))
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C2"] is False
        assert "room_count_ambiguous" in d.review_reasons

    def test_assessed_null(self, cfg):
        q = _base_q(room_count_assessed=ef(None, Source.ABSENT))
        d = route(q, [], cfg)
        assert d.checks["C2"] is False
        assert "room_count_ambiguous" in d.review_reasons


# --- C3: photo consistency -------------------------------------------------


class TestC3:
    def test_no_photos(self, cfg):
        q = _base_q(photo_assessment=[])
        d = route(q, [], cfg)
        assert d.checks["C3"] is False
        assert "no_usable_photos" in d.review_reasons

    def test_photos_no_mould(self, cfg):
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=False,
                            room_type_guess=ef(RoomType.BATHROOM)),
        ])
        d = route(q, [], cfg)
        assert "no_usable_photos" in d.review_reasons

    def test_photo_room_mismatch(self, cfg):
        # photos show bathroom + bedroom, claimed bathroom
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO)),
        ])
        d = route(q, [], cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons

    def test_photo_guess_absent(self, cfg):
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(None, Source.ABSENT)),
        ])
        d = route(q, [], cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons


# --- C4: no escalation signals ---------------------------------------------


class TestC4:
    def test_one_signal(self, cfg):
        q = _base_q(escalation_signals=[EscalationSignal.SUBFLOOR_OR_CAVITY])
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C4"] is False
        assert "escalation_subfloor_or_cavity" in d.review_reasons

    def test_multiple_signals_each_get_reason(self, cfg):
        q = _base_q(escalation_signals=[
            EscalationSignal.WATER_DAMAGE,
            EscalationSignal.SPREADING_LANGUAGE,
        ])
        d = route(q, [], cfg)
        assert "escalation_water_damage" in d.review_reasons
        assert "escalation_spreading_language" in d.review_reasons

    def test_pre1980_with_disturbance(self, cfg):
        q = _base_q(escalation_signals=[EscalationSignal.PRE_1980_WITH_DISTURBANCE])
        d = route(q, [], cfg)
        assert "escalation_pre_1980_with_disturbance" in d.review_reasons
        assert d.route == Route.REVIEW


# --- C5: mandatory fields --------------------------------------------------


class TestC5:
    def test_missing_phone_and_email(self, cfg):
        q = _base_q(requester=Contact(
            name=ef("Jane"), phone=ef(None, Source.ABSENT), email=ef(None, Source.ABSENT),
        ))
        d = route(q, [], cfg)
        assert d.checks["C5"] is False
        assert any("missing_required_fields" in r and "requester_contact" in r
                   for r in d.review_reasons)

    def test_missing_name(self, cfg):
        q = _base_q(requester=Contact(
            name=ef(None, Source.ABSENT), phone=ef("0412"), email=ef("j@x.com"),
        ))
        d = route(q, [], cfg)
        assert d.checks["C5"] is False
        assert any("requester_name" in r for r in d.review_reasons)

    def test_missing_postcode(self, cfg):
        q = _base_q(property_address=Address(
            street=ef("12 Main St"), suburb=ef("Toowong"), state=ef("QLD"),
            postcode=ef(None, Source.ABSENT),
        ))
        d = route(q, [], cfg)
        assert d.checks["C5"] is False
        assert any("address_postcode" in r for r in d.review_reasons)

    def test_inferred_contact_fails(self, cfg):
        # source=inferred is not acceptable for mandatory fields (SPEC §8 C5)
        q = _base_q(requester=Contact(
            name=ef("Jane"), phone=ef("0412"), email=ef(None, Source.INFERRED),
        ))
        # phone is still real, so contact passes; but let's make phone inferred too
        q = _base_q(requester=Contact(
            name=ef("Jane", Source.INFERRED), phone=ef("0412"), email=ef("j@x.com"),
        ))
        d = route(q, [], cfg)
        assert d.checks["C5"] is False
        assert any("requester_name" in r for r in d.review_reasons)

    def test_missing_urgency(self, cfg):
        q = _base_q(urgency=ef(None, Source.ABSENT))
        d = route(q, [], cfg)
        assert d.checks["C5"] is False
        assert any("urgency" in r for r in d.review_reasons)


# --- C6: requester authorised ----------------------------------------------


class TestC6:
    def test_tenant_fails(self, cfg):
        q = _base_q(requester_type=ef(RequesterType.TENANT, Source.EMAIL_BODY, "I rent"))
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C6"] is False
        assert "requester_not_authorised" in d.review_reasons

    def test_commercial_fails(self, cfg):
        q = _base_q(requester_type=ef(RequesterType.COMMERCIAL))
        d = route(q, [], cfg)
        assert d.checks["C6"] is False
        assert "requester_not_authorised" in d.review_reasons

    def test_pm_passes(self, cfg):
        q = _base_q(requester_type=ef(RequesterType.PROPERTY_MANAGER, Source.EMAIL_BODY, "I manage"))
        d = route(q, [], cfg)
        assert d.checks["C6"] is True
        # still AUTO_PUSH if everything else passes
        assert d.route == Route.AUTO_PUSH


# --- C7: in service zone ---------------------------------------------------


class TestC7:
    def test_out_of_zone(self, cfg):
        q = _base_q(service_zone=ServiceZone.OUT_OF_ZONE)
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C7"] is False
        assert "out_of_service_zone" in d.review_reasons

    def test_unknown_zone_fails(self, cfg):
        q = _base_q(service_zone=ServiceZone.UNKNOWN)
        d = route(q, [], cfg)
        assert d.checks["C7"] is False
        assert "out_of_service_zone" in d.review_reasons

    def test_sydney_passes(self, cfg):
        q = _base_q(service_zone=ServiceZone.GREATER_SYDNEY)
        d = route(q, [], cfg)
        assert d.checks["C7"] is True


# --- C8: confidence floor --------------------------------------------------


class TestC8:
    def test_below_floor(self, cfg):
        q = _base_q(model_confidence_single_room=0.50)
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C8"] is False
        assert "low_model_confidence" in d.review_reasons

    def test_at_floor_passes(self, cfg):
        q = _base_q(model_confidence_single_room=0.85)  # == floor
        d = route(q, [], cfg)
        assert d.checks["C8"] is True

    def test_floor_is_extra_brake(self, cfg):
        # C1 also fails; both reasons present (C8 never substitutes C1-7)
        q = _base_q(model_confidence_single_room=0.10,
                    room_count_stated=ef(2),
                    rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)])
        d = route(q, [], cfg)
        assert "room_count_not_one" in d.review_reasons
        assert "low_model_confidence" in d.review_reasons


# --- shadow mode -----------------------------------------------------------


class TestShadowMode:
    def test_shadow_mode_default_true(self, cfg):
        d = route(_base_q(), [], cfg)
        assert d.shadow_mode is True

    def test_shadow_mode_off_in_config(self):
        from quote_intake.config import RoutingSettings
        c = Settings(routing=RoutingSettings(shadow_mode=False, confidence_floor=0.85))
        d = route(_base_q(), [], c)
        assert d.shadow_mode is False
        # route still computed; placement handled by pipeline, not router
        assert d.route == Route.AUTO_PUSH


# --- safety: no error -> AUTO_PUSH, multiple failures accumulate ------------


class TestSafety:
    def test_multiple_failures_all_reasons(self, cfg):
        q = _base_q(
            room_count_stated=ef(2),
            rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)],
            room_count_assessed=ef(3),
            requester_type=ef(RequesterType.TENANT),
            service_zone=ServiceZone.OUT_OF_ZONE,
            model_confidence_single_room=0.10,
            escalation_signals=[EscalationSignal.WATER_DAMAGE],
        )
        d = route(q, [], cfg)
        assert d.route == Route.REVIEW
        assert "room_count_not_one" in d.review_reasons
        assert "room_count_ambiguous" in d.review_reasons
        assert "requester_not_authorised" in d.review_reasons
        assert "out_of_service_zone" in d.review_reasons
        assert "low_model_confidence" in d.review_reasons
        assert "escalation_water_damage" in d.review_reasons

    def test_router_is_pure(self, cfg):
        # route must not depend on images list contents for the rubric itself
        d1 = route(_base_q(), [], cfg)
        d2 = route(_base_q(), None, cfg)  # type: ignore[arg-type]
        assert d1.route == d2.route
        assert d1.review_reasons == d2.review_reasons
