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
    ImageAsset,
    ImageRole,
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


def _asset(h: str) -> ImageAsset:
    """A minimal stored ImageAsset with content hash ``h``."""
    return ImageAsset(hash=h, role=ImageRole.ATTACHMENT, stored_path=f"images/x/{h}.png")


@pytest.fixture
def cfg() -> Settings:
    return Settings()  # defaults: confidence_floor=0.85, shadow_mode=True


@pytest.fixture
def one_image() -> list[ImageAsset]:
    """The single stored image the baseline photo_assessment (hash 'h1') is
    grounded against. C3 now cross-checks photo_assessment against the stored
    images (reviewer finding 2), so AUTO_PUSH-expecting tests must supply this."""
    return [_asset("h1")]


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
    def test_baseline_auto_push(self, cfg, one_image):
        d = route(_base_q(), one_image, cfg)
        assert d.route == Route.AUTO_PUSH
        assert d.review_reasons == []
        assert all(d.checks.values())

    def test_checks_dict_has_all_eight(self, cfg, one_image):
        d = route(_base_q(), one_image, cfg)
        for i in range(1, 9):
            assert f"C{i}" in d.checks
            assert d.checks[f"C{i}"] is True


# --- C1: single room stated ------------------------------------------------


class TestC1:
    def test_two_rooms_stated(self, cfg, one_image):
        q = _base_q(room_count_stated=ef(2, Source.EMAIL_BODY, "two rooms"),
                    rooms_claimed=[
                        ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)
                    ])
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C1"] is False
        assert "room_count_not_one" in d.review_reasons

    def test_stated_one_but_two_claimed(self, cfg, one_image):
        q = _base_q(room_count_stated=ef(1),
                    rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)])
        d = route(q, one_image, cfg)
        assert d.checks["C1"] is False
        assert "room_count_not_one" in d.review_reasons

    def test_stated_null(self, cfg, one_image):
        q = _base_q(room_count_stated=ef(None, Source.ABSENT),
                    rooms_claimed=[ef(RoomType.BATHROOM)])
        d = route(q, one_image, cfg)
        assert d.checks["C1"] is False


# --- C2: assessment agrees -------------------------------------------------


class TestC2:
    def test_assessed_two(self, cfg, one_image):
        q = _base_q(room_count_assessed=ef(2, Source.PHOTO, "two rooms in photos"))
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C2"] is False
        assert "room_count_ambiguous" in d.review_reasons

    def test_assessed_null(self, cfg, one_image):
        q = _base_q(room_count_assessed=ef(None, Source.ABSENT))
        d = route(q, one_image, cfg)
        assert d.checks["C2"] is False
        assert "room_count_ambiguous" in d.review_reasons


# --- C3: photo consistency -------------------------------------------------


class TestC3:
    def test_no_photos(self, cfg):
        q = _base_q(photo_assessment=[])
        d = route(q, [], cfg)
        assert d.checks["C3"] is False
        assert "no_usable_photos" in d.review_reasons

    def test_no_stored_images_hallucinated_assessment(self, cfg):
        # reviewer finding 2: photo_assessment asserts a mould-visible photo but
        # no image was actually stored -> must fail C3 (no_usable_photos), never
        # AUTO_PUSH.
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
        ])
        d = route(q, [], cfg)
        assert d.checks["C3"] is False
        assert "no_usable_photos" in d.review_reasons
        assert d.route == Route.REVIEW

    def test_assessment_hash_not_in_stored_images(self, cfg, one_image):
        # stored image hash 'h1' but assessment references 'deadbeef' (not stored)
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="deadbeefdeadbeef", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
        ])
        d = route(q, one_image, cfg)
        assert d.checks["C3"] is False
        assert "no_usable_photos" in d.review_reasons

    def test_photos_no_mould(self, cfg, one_image):
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=False,
                            room_type_guess=ef(RoomType.BATHROOM)),
        ])
        d = route(q, one_image, cfg)
        assert "no_usable_photos" in d.review_reasons

    def test_photo_room_mismatch(self, cfg):
        # photos show bathroom + bedroom, claimed bathroom; both hashes stored
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO)),
        ])
        d = route(q, [_asset("h1"), _asset("h2")], cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons

    def test_photo_guess_absent(self, cfg, one_image):
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(None, Source.ABSENT)),
        ])
        d = route(q, one_image, cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons

    def test_ungrounded_mould_visible_assessment_fails_c3(self, cfg, one_image):
        """Reviewer round-4 finding 2 (regression): a mould-visible assessment
        whose image_hash matches no stored image must FAIL C3, not be silently
        dropped. The old code dropped ungrounded assessments and ran the
        consistency check over the grounded remainder, so one grounded
        bathroom + one hallucinated bedroom (both mould_visible, single
        bathroom claimed, confidence 0.95) wrongly routed AUTO_PUSH. The
        hallucinated second-room assessment is evidence of extractor
        unreliability and must block the gate."""
        q = _base_q(
            model_confidence_single_room=0.95,
            photo_assessment=[
                PhotoAssessment(image_hash="h1", mould_visible=True,
                                room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
                PhotoAssessment(image_hash="hallucinated999", mould_visible=True,
                                room_type_guess=ef(RoomType.BEDROOM, Source.PHOTO)),
            ],
        )
        # one_image = [_asset("h1")] — only h1 is stored
        d = route(q, one_image, cfg)
        assert d.checks["C3"] is False, (
            "ungrounded mould-visible assessment must fail C3 (round-4 finding 2)")
        assert d.route == Route.REVIEW, (
            "the partial-hallucination extraction must NOT route AUTO_PUSH "
            "(round-4 finding 2 gate hole)")
        assert "photo_room_mismatch" in d.review_reasons

    def test_texty_rendered_page_is_not_a_photo(self, cfg):
        """Reviewer finding 4 (a17 regression): the rendered page of a typed
        PDF (quote-request form) is a picture of a document, not a photograph.
        A mould-visible assessment carried only by it must fail C3 with
        no_usable_photos, never AUTO_PUSH."""
        images = [ImageAsset(hash="h1", role=ImageRole.RENDERED_PAGE,
                             stored_path="images/x/h1.png",
                             page_text_chars=420)]
        d = route(_base_q(), images, cfg)
        assert d.checks["C3"] is False
        assert d.route == Route.REVIEW
        assert "no_usable_photos" in d.review_reasons

    def test_scanned_rendered_page_is_a_photo(self, cfg):
        """The g05 shape: a rendered page whose source page has no text layer
        is a photographic scan and satisfies C3."""
        images = [ImageAsset(hash="h1", role=ImageRole.RENDERED_PAGE,
                             stored_path="images/x/h1.png",
                             page_text_chars=0)]
        d = route(_base_q(), images, cfg)
        assert d.checks["C3"] is True
        assert d.route == Route.AUTO_PUSH

    def test_rendered_page_unknown_text_layer_not_usable(self, cfg):
        """An unrecorded text layer cannot prove the page photographic —
        fail toward REVIEW."""
        images = [ImageAsset(hash="h1", role=ImageRole.RENDERED_PAGE,
                             stored_path="images/x/h1.png")]
        d = route(_base_q(), images, cfg)
        assert d.checks["C3"] is False
        assert "no_usable_photos" in d.review_reasons

    def test_form_page_assertion_alongside_real_photo_still_checked(self, cfg):
        """A form-page mould assertion next to a real photo is not silently
        dropped: consistency still runs over ALL grounded mould-visible
        assessments, so the conflicting room guess fails C3."""
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
            PhotoAssessment(image_hash="h2", mould_visible=True,
                            room_type_guess=ef(RoomType.LAUNDRY, Source.PHOTO)),
        ])
        images = [
            _asset("h1"),  # real attachment photo
            ImageAsset(hash="h2", role=ImageRole.RENDERED_PAGE,
                       stored_path="images/x/h2.png", page_text_chars=420),
        ]
        d = route(q, images, cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons

    def test_unassessed_given_image_fails_c3(self, cfg):
        """Reviewer finding 3 (a15 regression): grounding must run both ways.
        Two photos were stored and shown to the extractor but only one has a
        photo_assessment entry — the unassessed one could be the second room,
        so C3 must fail (photo_room_mismatch), never AUTO_PUSH."""
        q = _base_q()  # assesses only h1
        d = route(q, [_asset("h1"), _asset("h2")], cfg)
        assert d.checks["C3"] is False
        assert d.route == Route.REVIEW
        assert "photo_room_mismatch" in d.review_reasons

    def test_unassessed_non_mould_assessment_counts_as_covered(self, cfg):
        """Coverage requires an assessment *entry* per given image, not a
        mould-visible one: a second photo honestly assessed as no-mould is
        covered (C2/consistency handle its content)."""
        q = _base_q(photo_assessment=[
            PhotoAssessment(image_hash="h1", mould_visible=True,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
            PhotoAssessment(image_hash="h2", mould_visible=False,
                            room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
        ])
        d = route(q, [_asset("h1"), _asset("h2")], cfg)
        assert d.checks["C3"] is True

    def test_unassessed_embedded_image_not_given_passes(self, cfg):
        """Coverage runs over the set the extractor was *given* (attachments +
        rendered pages; embedded only when no rendered pages — mirrors
        select_images_for_extraction). An embedded image alongside a rendered
        page is never sent, so its lack of assessment is not a failure."""
        images = [
            ImageAsset(hash="h1", role=ImageRole.RENDERED_PAGE,
                       stored_path="images/x/h1.png", page_text_chars=0),
            ImageAsset(hash="h3", role=ImageRole.PDF_EMBEDDED,
                       stored_path="images/x/h3.png"),
        ]
        d = route(_base_q(), images, cfg)
        assert d.checks["C3"] is True

    def test_unassessed_embedded_image_is_given_when_no_rendered(self, cfg):
        """Without rendered pages the embedded images ARE sent to the
        extractor, so an unassessed one fails coverage."""
        images = [
            ImageAsset(hash="h1", role=ImageRole.ATTACHMENT,
                       stored_path="images/x/h1.png"),
            ImageAsset(hash="h3", role=ImageRole.PDF_EMBEDDED,
                       stored_path="images/x/h3.png"),
        ]
        d = route(_base_q(), images, cfg)
        assert d.checks["C3"] is False
        assert "photo_room_mismatch" in d.review_reasons

    def test_ungrounded_mould_visible_blocks_even_when_guess_matches(self, cfg, one_image):
        """A stricter variant: the ungrounded assessment even *agrees* with
        the claimed room, yet because its hash matches no stored image the
        gate must still fail — the bad hash alone is the failure (round-4
        finding 2). Without this, the model could satisfy C3 by echoing the
        claimed room on a phantom image."""
        q = _base_q(
            model_confidence_single_room=0.95,
            photo_assessment=[
                PhotoAssessment(image_hash="h1", mould_visible=True,
                                room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
                PhotoAssessment(image_hash="phantomaaa", mould_visible=True,
                                room_type_guess=ef(RoomType.BATHROOM, Source.PHOTO)),
            ],
        )
        d = route(q, one_image, cfg)
        assert d.checks["C3"] is False
        assert d.route == Route.REVIEW
        assert "photo_room_mismatch" in d.review_reasons


# --- C4: no escalation signals ---------------------------------------------


class TestC4:
    def test_one_signal(self, cfg, one_image):
        q = _base_q(escalation_signals=[EscalationSignal.SUBFLOOR_OR_CAVITY])
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C4"] is False
        assert "escalation_subfloor_or_cavity" in d.review_reasons

    def test_multiple_signals_each_get_reason(self, cfg, one_image):
        q = _base_q(escalation_signals=[
            EscalationSignal.WATER_DAMAGE,
            EscalationSignal.SPREADING_LANGUAGE,
        ])
        d = route(q, one_image, cfg)
        assert "escalation_water_damage" in d.review_reasons
        assert "escalation_spreading_language" in d.review_reasons

    def test_pre1980_with_disturbance(self, cfg, one_image):
        q = _base_q(escalation_signals=[EscalationSignal.PRE_1980_WITH_DISTURBANCE])
        d = route(q, one_image, cfg)
        assert "escalation_pre_1980_with_disturbance" in d.review_reasons
        assert d.route == Route.REVIEW

    def test_subfloor_derived_even_when_model_omits_signal(self, cfg, one_image):
        # reviewer finding 3: subfloor in rooms_claimed but the model did NOT
        # flag escalation_signals. The router must derive subfloor_or_cavity.
        q = _base_q(
            rooms_claimed=[ef(RoomType.SUBFLOOR, Source.EMAIL_BODY, "subfloor")],
            room_count_stated=ef(1, Source.EMAIL_BODY, "one area"),
            room_count_assessed=ef(1, Source.PHOTO, "one area"),
            photo_assessment=[
                PhotoAssessment(image_hash="h1", mould_visible=True,
                                room_type_guess=ef(RoomType.SUBFLOOR, Source.PHOTO)),
            ],
            escalation_signals=[],  # model omitted the flag
            model_confidence_single_room=0.95,
        )
        d = route(q, one_image, cfg)
        assert d.checks["C4"] is False
        assert "escalation_subfloor_or_cavity" in d.review_reasons
        assert d.route == Route.REVIEW


# --- C5: mandatory fields --------------------------------------------------


class TestC5:
    def test_missing_phone_and_email(self, cfg, one_image):
        q = _base_q(requester=Contact(
            name=ef("Jane"), phone=ef(None, Source.ABSENT), email=ef(None, Source.ABSENT),
        ))
        d = route(q, one_image, cfg)
        assert d.checks["C5"] is False
        assert any("missing_required_fields" in r and "requester_contact" in r
                   for r in d.review_reasons)

    def test_missing_name(self, cfg, one_image):
        q = _base_q(requester=Contact(
            name=ef(None, Source.ABSENT), phone=ef("0412"), email=ef("j@x.com"),
        ))
        d = route(q, one_image, cfg)
        assert d.checks["C5"] is False
        assert any("requester_name" in r for r in d.review_reasons)

    def test_missing_postcode(self, cfg, one_image):
        q = _base_q(property_address=Address(
            street=ef("12 Main St"), suburb=ef("Toowong"), state=ef("QLD"),
            postcode=ef(None, Source.ABSENT),
        ))
        d = route(q, one_image, cfg)
        assert d.checks["C5"] is False
        assert any("address_postcode" in r for r in d.review_reasons)

    def test_inferred_contact_fails(self, cfg, one_image):
        # source=inferred is not acceptable for mandatory fields (SPEC §8 C5)
        q = _base_q(requester=Contact(
            name=ef("Jane"), phone=ef("0412"), email=ef(None, Source.INFERRED),
        ))
        # phone is still real, so contact passes; but let's make phone inferred too
        q = _base_q(requester=Contact(
            name=ef("Jane", Source.INFERRED), phone=ef("0412"), email=ef("j@x.com"),
        ))
        d = route(q, one_image, cfg)
        assert d.checks["C5"] is False
        assert any("requester_name" in r for r in d.review_reasons)

    def test_missing_urgency(self, cfg, one_image):
        q = _base_q(urgency=ef(None, Source.ABSENT))
        d = route(q, one_image, cfg)
        assert d.checks["C5"] is False
        assert any("urgency" in r for r in d.review_reasons)


# --- C6: requester authorised ----------------------------------------------


class TestC6:
    def test_tenant_fails(self, cfg, one_image):
        q = _base_q(requester_type=ef(RequesterType.TENANT, Source.EMAIL_BODY, "I rent"))
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C6"] is False
        assert "requester_not_authorised" in d.review_reasons

    def test_commercial_fails(self, cfg, one_image):
        q = _base_q(requester_type=ef(RequesterType.COMMERCIAL))
        d = route(q, one_image, cfg)
        assert d.checks["C6"] is False
        assert "requester_not_authorised" in d.review_reasons

    def test_pm_passes(self, cfg, one_image):
        q = _base_q(requester_type=ef(RequesterType.PROPERTY_MANAGER, Source.EMAIL_BODY, "I manage"))
        d = route(q, one_image, cfg)
        assert d.checks["C6"] is True
        # still AUTO_PUSH if everything else passes
        assert d.route == Route.AUTO_PUSH


# --- C7: in service zone ---------------------------------------------------


class TestC7:
    def test_out_of_zone(self, cfg, one_image):
        q = _base_q(service_zone=ServiceZone.OUT_OF_ZONE)
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C7"] is False
        assert "out_of_service_zone" in d.review_reasons

    def test_unknown_zone_fails(self, cfg, one_image):
        q = _base_q(service_zone=ServiceZone.UNKNOWN)
        d = route(q, one_image, cfg)
        assert d.checks["C7"] is False
        assert "out_of_service_zone" in d.review_reasons

    def test_sydney_passes(self, cfg, one_image):
        q = _base_q(service_zone=ServiceZone.GREATER_SYDNEY)
        d = route(q, one_image, cfg)
        assert d.checks["C7"] is True


# --- C8: confidence floor --------------------------------------------------


class TestC8:
    def test_below_floor(self, cfg, one_image):
        q = _base_q(model_confidence_single_room=0.50)
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert d.checks["C8"] is False
        assert "low_model_confidence" in d.review_reasons

    def test_at_floor_passes(self, cfg, one_image):
        q = _base_q(model_confidence_single_room=0.85)  # == floor
        d = route(q, one_image, cfg)
        assert d.checks["C8"] is True

    def test_floor_is_extra_brake(self, cfg, one_image):
        # C1 also fails; both reasons present (C8 never substitutes C1-7)
        q = _base_q(model_confidence_single_room=0.10,
                    room_count_stated=ef(2),
                    rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)])
        d = route(q, one_image, cfg)
        assert "room_count_not_one" in d.review_reasons
        assert "low_model_confidence" in d.review_reasons


# --- shadow mode -----------------------------------------------------------


class TestShadowMode:
    def test_shadow_mode_default_true(self, cfg, one_image):
        d = route(_base_q(), one_image, cfg)
        assert d.shadow_mode is True

    def test_shadow_mode_off_in_config(self, one_image):
        from quote_intake.config import RoutingSettings
        c = Settings(routing=RoutingSettings(shadow_mode=False, confidence_floor=0.85))
        d = route(_base_q(), one_image, c)
        assert d.shadow_mode is False
        # route still computed; placement handled by pipeline, not router
        assert d.route == Route.AUTO_PUSH


# --- safety: no error -> AUTO_PUSH, multiple failures accumulate ------------


class TestSafety:
    def test_multiple_failures_all_reasons(self, cfg, one_image):
        q = _base_q(
            room_count_stated=ef(2),
            rooms_claimed=[ef(RoomType.BATHROOM), ef(RoomType.BEDROOM)],
            room_count_assessed=ef(3),
            requester_type=ef(RequesterType.TENANT),
            service_zone=ServiceZone.OUT_OF_ZONE,
            model_confidence_single_room=0.10,
            escalation_signals=[EscalationSignal.WATER_DAMAGE],
        )
        d = route(q, one_image, cfg)
        assert d.route == Route.REVIEW
        assert "room_count_not_one" in d.review_reasons
        assert "room_count_ambiguous" in d.review_reasons
        assert "requester_not_authorised" in d.review_reasons
        assert "out_of_service_zone" in d.review_reasons
        assert "low_model_confidence" in d.review_reasons
        assert "escalation_water_damage" in d.review_reasons

    def test_router_is_pure(self, cfg, one_image):
        # route is pure: deterministic in (q, images, cfg). Same inputs -> same
        # output. (Previously asserted images-independence, which was the bug
        # finding 2 fixes — the rubric now correctly depends on stored images.)
        d1 = route(_base_q(), one_image, cfg)
        d2 = route(_base_q(), list(one_image), cfg)
        assert d1.route == d2.route
        assert d1.review_reasons == d2.review_reasons
