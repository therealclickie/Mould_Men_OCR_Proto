"""Extraction (SPEC §6.4).

``VisionExtractor`` protocol: ``extract(body_text, images) -> QuoteRequest``.

- :class:`FakeExtractor` — deterministic, fixture-driven. All CI / golden tests
  run against the fake; no network, no API key (SC-8).
- :class:`AnthropicExtractor` — real model call (implemented in a later module;
  imported lazily so the module imports cleanly without ``anthropic`` network).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Protocol, runtime_checkable

from quote_intake.config import Settings
from quote_intake.models import ImageAsset, ImageRole, QuoteRequest, Sender


def select_images_for_extraction(images: List[ImageAsset]) -> List[ImageAsset]:
    """The subset of stored images actually shown to the extractor (SPEC §6.4):
    attachment photos and rendered PDF pages always; embedded PDF images only
    when there are no rendered pages (they are already visible in the render).

    This is the single source of truth for that selection:
    ``AnthropicExtractor._build_messages`` builds its image blocks from it, and
    the router's C3 coverage check iterates the same set (reviewer finding 3 —
    an image the extractor was shown but never assessed must fail the gate).
    Keep both call sites on this helper so they cannot drift apart.
    """
    has_rendered = any(a.role == ImageRole.RENDERED_PAGE for a in images)
    chosen: List[ImageAsset] = []
    for a in images:
        if a.role in (ImageRole.ATTACHMENT, ImageRole.RENDERED_PAGE):
            chosen.append(a)
        elif a.role == ImageRole.PDF_EMBEDDED and not has_rendered:
            chosen.append(a)
    return chosen


@runtime_checkable
class VisionExtractor(Protocol):
    """Extract a structured QuoteRequest from email body + images.

    ``sender`` (optional, FIX_TASKS task 4) carries the From-header display
    name and address so the extractor can populate requester identity with
    source ``form`` for sign-off-only bodies. Existing 2-arg callers continue
    to work (sender defaults to an empty Sender).
    """

    def extract(self, body_text: str, images: List[ImageAsset],
                sender: Optional[Sender] = None) -> QuoteRequest:
        ...


# --- FakeExtractor ---------------------------------------------------------


class FakeExtractor:
    """Deterministic, fixture-driven extractor (SPEC §6.4 FakeExtractor).

    Looks up the expected QuoteRequest for an email's ``email_id`` from a
    fixtures map. The map is loaded from a directory of ``expected/<id>.json``
    files at construction time.

    The fake does *not* consult ``body_text`` or ``images`` — it returns the
    fixture's expected extraction verbatim. This isolates router/pipeline
    correctness from model variance (SC-4).
    """

    def __init__(self, fixtures_map: dict[str, QuoteRequest],
                 body_index: dict[str, str] | None = None):
        self._map = fixtures_map
        # body_text hash -> email_id, so emails with no images still resolve.
        self._body_index = body_index or {}

    @classmethod
    def from_dir(cls, fixtures_dir) -> "FakeExtractor":
        """Build a FakeExtractor from a directory containing ``expected/*.json``.

        Each expected JSON is ``{"quote_request": {...}, "expected_route": ...,
        "expected_review_reasons": [...], "body_text": "..."}``. The
        quote_request is loaded into a QuoteRequest keyed by its ``email_id``;
        a body_text -> email_id index is built so emails with no images still
        resolve (the extract protocol takes body_text + images only).
        """
        d = Path(fixtures_dir)
        m: dict[str, QuoteRequest] = {}
        body_index: dict[str, str] = {}
        expected_dir = d / "expected"
        if expected_dir.exists():
            for jf in expected_dir.glob("*.json"):
                data = json.loads(jf.read_text(encoding="utf-8"))
                qr = QuoteRequest.model_validate(data["quote_request"])
                m[qr.email_id] = qr
                bt = data.get("body_text", "")
                if bt:
                    body_index[_body_key(bt)] = qr.email_id
        return cls(m, body_index)

    @classmethod
    def combined(cls, *dirs) -> "FakeExtractor":
        """Load fixtures from multiple directories (golden + adversarial)."""
        m: dict[str, QuoteRequest] = {}
        body_index: dict[str, str] = {}
        for d in dirs:
            ex = cls.from_dir(d)
            m.update(ex._map)
            body_index.update(ex._body_index)
        return cls(m, body_index)

    def extract(self, body_text: str, images: List[ImageAsset],
                sender: Optional[Sender] = None) -> QuoteRequest:
        # The fake needs to know which email this is. The protocol is pure
        # (body_text, images, sender), so: prefer email_id from the first
        # image's stored_path (images/<email_id>/...); fall back to a
        # body_text index for emails with no images (e.g. "no photos"
        # fixtures). ``sender`` is accepted for protocol conformance but the
        # fake returns the fixture's expected extraction verbatim, so it does
        # not consult the From header (FIX_TASKS task 4: the live extractor and
        # fixture JSONs carry the requester identity).
        email_id = ""
        if images:
            parts = images[0].stored_path.split("/")
            if len(parts) >= 2:
                email_id = parts[1]
        if not email_id and body_text:
            email_id = self._body_index.get(_body_key(body_text), "")
            if not email_id:
                # The pipeline prepends a "Subject: ..." line to the extraction
                # text (reviewer finding 12); the fixture body index is keyed
                # by the plain body, so strip the prefix and retry.
                import re
                stripped = re.sub(r"^\s*Subject:[^\n]*\n+", "", body_text,
                                  count=1)
                email_id = self._body_index.get(_body_key(stripped), "")
        if email_id and email_id in self._map:
            qr = self._map[email_id].model_copy(deep=True)
            # Ground the fixture's symbolic photo_assessment hashes against the
            # actually-stored images so the router's C3 cross-check (reviewer
            # finding 2) is meaningful: a mould-visible assessment must
            # reference a real stored image. Fixture JSONs use placeholder
            # hashes (h1, h2, ...); rewrite them to real stored hashes
            # positionally, cycling through stored hashes when there are more
            # assessments than images. Room guesses / mould flags are preserved
            # from the fixture so routing expectations stay deterministic.
            stored_hashes = [a.hash for a in images]
            if stored_hashes and qr.photo_assessment:
                for i, pa in enumerate(qr.photo_assessment):
                    pa.image_hash = stored_hashes[i % len(stored_hashes)]
            return qr
        # DECISION: unknown email_id -> return an empty QuoteRequest marked
        # with email_id; the router routes it to REVIEW via the rubric.
        return QuoteRequest(email_id=email_id)


def _body_key(body_text: str) -> str:
    """Stable key for body_text matching (strip + collapse whitespace)."""
    import re
    return re.sub(r"\s+", " ", body_text or "").strip()


def make_extractor(settings: Settings, fixtures_dirs=None) -> VisionExtractor:
    """Factory: build the configured extractor.

    ``provider=anthropic`` -> AnthropicExtractor (imported lazily).
    ``provider=fake`` (or no API key present) -> FakeExtractor from fixtures.
    CI always uses fake (SC-8).
    """
    provider = settings.extractor.provider.lower()
    if provider == "fake":
        if fixtures_dirs is None:
            return FakeExtractor({})
        return FakeExtractor.combined(*fixtures_dirs)
    if provider == "anthropic":
        # Lazy import so the module loads without network/key in CI.
        from quote_intake.anthropic_extractor import AnthropicExtractor
        return AnthropicExtractor(settings)
    # DECISION: unknown provider -> fake (safe default, routes to REVIEW).
    # (reviewer finding 9: the previous form passed a FakeExtractor *instance* as
    # the fixtures_map when fixtures_dirs was provided, so the first lookup
    # raised TypeError. Build the combined map instead.)
    if fixtures_dirs is None:
        return FakeExtractor({})
    return FakeExtractor.combined(*fixtures_dirs)
