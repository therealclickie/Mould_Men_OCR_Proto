"""Pydantic models for the quote intake pipeline.

Per SPEC.md §6.4. Every leaf field of QuoteRequest is an ExtractedField[T]
carrying value + source attribution + a verbatim evidence snippet.
"""

from __future__ import annotations

from enum import Enum
from typing import Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

T = TypeVar("T")


def _ef() -> "ExtractedField":
    """Default factory: an absent ExtractedField (no value, source=absent)."""
    return ExtractedField()


# --- Enums -----------------------------------------------------------------


class RequesterType(str, Enum):
    OWNER = "owner"
    PROPERTY_MANAGER = "property_manager"
    TENANT = "tenant"
    COMMERCIAL = "commercial"
    UNKNOWN = "unknown"


class ServiceZone(str, Enum):
    SEQ = "SEQ"
    GREATER_SYDNEY = "GREATER_SYDNEY"
    GREATER_MELBOURNE = "GREATER_MELBOURNE"
    OUT_OF_ZONE = "OUT_OF_ZONE"
    UNKNOWN = "unknown"


class RoomType(str, Enum):
    KITCHEN = "kitchen"
    BATHROOM = "bathroom"
    BEDROOM = "bedroom"
    LIVING_DINING = "living_dining"
    LAUNDRY = "laundry"
    HALLWAY = "hallway"
    STUDY = "study"
    STAIRWELL = "stairwell"
    GARAGE = "garage"
    SUBFLOOR = "subfloor"
    PATIO_SUNROOM = "patio_sunroom"
    WINDOWS_DOORS = "windows_doors"
    EXTERNAL_CEILINGS_EAVES = "external_ceilings_eaves"
    OTHER = "other"


class Source(str, Enum):
    EMAIL_BODY = "email_body"
    PDF_TEXT = "pdf_text"
    PHOTO = "photo"
    FORM = "form"
    INFERRED = "inferred"
    ABSENT = "absent"


class Severity(str, Enum):
    LIGHT = "light"
    MODERATE = "moderate"
    HEAVY = "heavy"
    UNKNOWN = "unknown"


class ShotType(str, Enum):
    CLOSEUP = "closeup"
    WIDE = "wide"
    UNKNOWN = "unknown"


class Urgency(str, Enum):
    ASAP = "asap"
    THIS_WEEK = "this_week"
    THIS_MONTH = "this_month"
    UNKNOWN = "unknown"


class EscalationSignal(str, Enum):
    SUBFLOOR_OR_CAVITY = "subfloor_or_cavity"
    WATER_DAMAGE = "water_damage"
    SPREADING_LANGUAGE = "spreading_language"
    MULTIPLE_AREAS_LANGUAGE = "multiple_areas_language"
    HIDDEN_MOULD_SUSPECTED = "hidden_mould_suspected"
    COMMERCIAL_PROPERTY = "commercial_property"
    PRE_1980_WITH_DISTURBANCE = "pre_1980_with_disturbance"
    EXTENSIVE_SEVERITY = "extensive_severity"


class Route(str, Enum):
    AUTO_PUSH = "AUTO_PUSH"
    REVIEW = "REVIEW"


class ImageRole(str, Enum):
    ATTACHMENT = "attachment"
    PDF_EMBEDDED = "pdf_embedded"
    RENDERED_PAGE = "rendered_page"


# --- ExtractedField --------------------------------------------------------


class ExtractedField(BaseModel, Generic[T]):
    """A single leaf field: value + source + verbatim evidence snippet.

    `evidence` is a short verbatim snippet from the source material or an
    image reference (e.g. "attachment photo 3"). It must appear in the source
    material — the eval harness verifies this mechanically (SC-3).
    """

    model_config = ConfigDict(use_enum_values=False)

    value: Optional[T] = None
    source: Source = Source.ABSENT
    evidence: str = ""

    @property
    def present(self) -> bool:
        """True if the field has a non-None value and is not marked absent."""
        return self.value is not None and self.source != Source.ABSENT


# --- Contact / address sub-models ------------------------------------------


class Contact(BaseModel):
    name: ExtractedField[str] = Field(default_factory=_ef)
    phone: ExtractedField[str] = Field(default_factory=_ef)
    email: ExtractedField[str] = Field(default_factory=_ef)


class Company(BaseModel):
    name: ExtractedField[str] = Field(default_factory=_ef)
    address: ExtractedField[str] = Field(default_factory=_ef)


class Address(BaseModel):
    street: ExtractedField[str] = Field(default_factory=_ef)
    unit: ExtractedField[str] = Field(default_factory=_ef)
    suburb: ExtractedField[str] = Field(default_factory=_ef)
    state: ExtractedField[str] = Field(default_factory=_ef)
    postcode: ExtractedField[str] = Field(default_factory=_ef)

    def is_complete(self) -> bool:
        """A full address requires street, suburb, state, postcode (unit optional)."""
        return all(
            getattr(self, f).present for f in ("street", "suburb", "state", "postcode")
        )


# --- Photo assessment ------------------------------------------------------


class PhotoAssessment(BaseModel):
    image_hash: str
    room_type_guess: ExtractedField[RoomType] = Field(default_factory=_ef)
    shot_type: ShotType = ShotType.UNKNOWN
    mould_visible: bool = False
    severity_guess: Severity = Severity.UNKNOWN


# --- QuoteRequest ----------------------------------------------------------


class QuoteRequest(BaseModel):
    """The full structured extraction of one email.

    Schema mirrors SPEC.md §6.4. service_zone is derived in code from the
    postcode (via config lookup), never asked of the LLM.
    """

    model_config = ConfigDict(use_enum_values=False)

    email_id: str = ""
    requester_type: ExtractedField[RequesterType] = Field(default_factory=_ef)
    requester: Contact = Field(default_factory=Contact)
    secondary_contacts: List[Contact] = Field(default_factory=list)
    company: Company = Field(default_factory=Company)
    property_address: Address = Field(default_factory=Address)
    service_zone: ServiceZone = ServiceZone.UNKNOWN
    pre_1980: ExtractedField[bool] = Field(default_factory=_ef)
    rooms_claimed: List[ExtractedField[RoomType]] = Field(default_factory=list)
    room_count_stated: ExtractedField[int] = Field(default_factory=_ef)
    photo_assessment: List[PhotoAssessment] = Field(default_factory=list)
    room_count_assessed: ExtractedField[int] = Field(default_factory=_ef)
    escalation_signals: List[EscalationSignal] = Field(default_factory=list)
    urgency: ExtractedField[Urgency] = Field(default_factory=_ef)
    # SPEC §6.4: float 0–1. Range-validated so a live model returning 1.5 or a
    # negative value cannot pass through (reviewer finding 10).
    model_confidence_single_room: float = Field(default=0.0, ge=0.0, le=1.0)
    notes: str = ""

    @model_validator(mode="after")
    def _validate_room_counts_non_negative(self) -> "QuoteRequest":
        """Room counts must be non-negative when present (reviewer finding 10)."""
        for fld, label in (
            (self.room_count_stated, "room_count_stated"),
            (self.room_count_assessed, "room_count_assessed"),
        ):
            if fld.value is not None and isinstance(fld.value, int) and fld.value < 0:
                raise ValueError(f"{label} must be >= 0, got {fld.value}")
        return self


# --- Image & email structures ---------------------------------------------


class ImageAsset(BaseModel):
    """A stored image with full provenance (SPEC §6.2/§6.3)."""

    model_config = ConfigDict(use_enum_values=False)

    hash: str  # sha256[:16] content address
    role: ImageRole
    source_file: str = ""  # original filename / pdf filename
    page: Optional[int] = None  # 1-based page for rendered/embedded
    xref: Optional[int] = None  # PyMuPDF xref for embedded images
    bbox: Optional[List[float]] = None  # bounding box where recoverable
    width: int = 0
    height: int = 0
    format: str = ""  # original format e.g. "jpeg", "png"
    stored_path: str = ""  # relative path under images/<email_id>/
    original_filename: str = ""
    # Rendered pages only: non-whitespace character count of the source page's
    # text layer. C3 counts a rendered page as a usable *photograph* only when
    # this is trivial (a photographic scan, e.g. g05) — never when the page is
    # a typed document (reviewer finding 4: a form page is not a photo).
    # None = unrecorded, which cannot prove the page photographic.
    page_text_chars: Optional[int] = None


class Attachment(BaseModel):
    """An email attachment as parsed from a .eml."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    filename: str
    mime: str
    content: bytes  # raw bytes


class Sender(BaseModel):
    """The From-header identity supplied to the extractor (FIX_TASKS task 4).

    Display name and address parsed from the From header. Emails where the
    requester's name appears only in the From header (sign-off-only bodies) can
    still populate ``requester.name`` / ``requester.email`` with source
    ``form``. Both fields are ``""`` when the header is absent or unparseable.
    """

    display_name: str = ""
    email: str = ""


class ParsedEmail(BaseModel):
    """Output of email_parser.parse_eml (SPEC §6.1)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    email_id: str  # sha256(raw bytes)[:16]
    subject: str = ""
    from_addr: str = ""  # full From header value, e.g. "Jane <jane@x.com.au>"
    from_display_name: str = ""  # display-name part of From (FIX_TASKS task 4)
    from_email: str = ""  # addr-spec part of From (FIX_TASKS task 4)
    date: str = ""
    body_text: str = ""
    attachments: List[Attachment] = Field(default_factory=list)
    # Image parts whose payload could not be decoded (reviewer findings 5+11).
    # The pipeline forces REVIEW when non-empty: photographic evidence the
    # system could not read must never vanish silently (SPEC §4.2).
    failed_image_parts: List[str] = Field(default_factory=list)
    raw_bytes: bytes = b""
    parse_error: Optional[str] = None  # set when malformed


# --- Routing ---------------------------------------------------------------


class RoutingDecision(BaseModel):
    """Output of router.route (SPEC §6.5/§8). Pure, no I/O."""

    model_config = ConfigDict(use_enum_values=False)

    route: Route
    checks: dict  # {"C1": bool, ..., "C8": bool}
    review_reasons: List[str] = Field(default_factory=list)
    shadow_mode: bool = True


# --- Decision log record ---------------------------------------------------


class DecisionRecord(BaseModel):
    """One line of out/decisions.jsonl (SPEC §6.7) + the full in-memory result."""

    model_config = ConfigDict(use_enum_values=False)

    ts: str
    email_id: str
    route: Route
    shadow_mode: bool
    checks: dict
    review_reasons: List[str] = Field(default_factory=list)
    model_confidence_single_room: float = 0.0
    room_count_stated: Optional[int] = None
    room_count_assessed: Optional[int] = None
    pipeline_version: str = "0.1.0"
    extractor: str = "fake"
    duration_ms: int = 0
    # Non-logged payload kept alongside for the pipeline:
    quote_request: Optional[QuoteRequest] = None
    images: List[ImageAsset] = Field(default_factory=list)
    output_dir: str = ""
