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
from typing import List, Protocol, runtime_checkable

from quote_intake.config import Settings
from quote_intake.models import ImageAsset, QuoteRequest


@runtime_checkable
class VisionExtractor(Protocol):
    """Extract a structured QuoteRequest from email body + images."""

    def extract(self, body_text: str, images: List[ImageAsset]) -> QuoteRequest:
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

    def __init__(self, fixtures_map: dict[str, QuoteRequest]):
        self._map = fixtures_map

    @classmethod
    def from_dir(cls, fixtures_dir) -> "FakeExtractor":
        """Build a FakeExtractor from a directory containing ``expected/*.json``.

        Each expected JSON is ``{"quote_request": {...}, "expected_route": ...,
        "expected_review_reasons": [...]}``. The quote_request is loaded into a
        QuoteRequest keyed by its ``email_id``.
        """
        d = Path(fixtures_dir)
        m: dict[str, QuoteRequest] = {}
        expected_dir = d / "expected"
        if expected_dir.exists():
            for jf in expected_dir.glob("*.json"):
                data = json.loads(jf.read_text(encoding="utf-8"))
                qr = QuoteRequest.model_validate(data["quote_request"])
                m[qr.email_id] = qr
        return cls(m)

    @classmethod
    def combined(cls, *dirs) -> "FakeExtractor":
        """Load fixtures from multiple directories (golden + adversarial)."""
        m: dict[str, QuoteRequest] = {}
        for d in dirs:
            ex = cls.from_dir(d)
            m.update(ex._map)
        return cls(m)

    def extract(self, body_text: str, images: List[ImageAsset]) -> QuoteRequest:
        # The fake needs to know which email this is. Images carry the email_id
        # implicitly via stored_path, but the cleanest contract is: the pipeline
        # sets email_id on the request it builds. To keep the protocol pure
        # (body_text, images), we infer email_id from the first image's
        # stored_path (images/<email_id>/...).
        email_id = ""
        if images:
            # stored_path like "images/<email_id>/<hash>.<ext>"
            parts = images[0].stored_path.split("/")
            if len(parts) >= 2:
                email_id = parts[1]
        if email_id and email_id in self._map:
            qr = self._map[email_id]
            # ensure service_zone is recomputed by the pipeline, not baked in
            return qr
        # DECISION: unknown email_id -> return an empty QuoteRequest marked
        # with email_id; the router routes it to REVIEW via the rubric.
        return QuoteRequest(email_id=email_id)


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
    return FakeExtractor({} if fixtures_dirs is None else FakeExtractor.combined(*fixtures_dirs))
