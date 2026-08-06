"""AnthropicExtractor — real vision-LLM extraction (SPEC §6.4, §7).

Single ``messages`` call: system prompt (versioned at
``prompts/extract_system.md``), email body as text, then images as image
blocks. Response must be JSON only; code fences stripped defensively; validated
with pydantic. One retry on validation failure with the validation errors
appended to the prompt; second failure raises ``ExtractionInvalidError`` so the
pipeline routes to ``REVIEW`` with ``extraction_invalid``.

This module imports ``anthropic`` at module load (it is a pinned dep) but
constructs the client lazily on first ``extract`` call, so importing the module
does not require network access or an API key (SC-8). All CI tests use
``FakeExtractor`` and never touch this module.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from pathlib import Path
from typing import List

from pydantic import ValidationError

from quote_intake.config import Settings
from quote_intake.models import ImageAsset, QuoteRequest, Sender

log = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "extract_system.md"

# Supported image media types for the Anthropic API.
_MEDIA_BY_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


class ExtractionInvalidError(Exception):
    """Raised when the model response fails pydantic validation after retry."""


def load_system_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _strip_code_fences(text: str) -> str:
    """Defensively strip ```json ... ``` fences and any surrounding prose."""
    t = text.strip()
    # remove leading ```json or ``` and trailing ```
    fence = re.compile(r"^```(?:json)?\s*\n?|\n?```\s*$", re.IGNORECASE | re.MULTILINE)
    t = fence.sub("", t).strip()
    # if there's still prose around a JSON object, extract the first {...} block
    if t and not t.startswith("{"):
        start = t.find("{")
        if start != -1:
            # naive: take from first { to last }
            end = t.rfind("}")
            if end != -1 and end > start:
                t = t[start:end + 1]
    return t


def _resolve_image_path(asset: ImageAsset, base_dir: Path | None) -> Path:
    """Resolve a stored ImageAsset's path (reviewer finding 7).

    ``stored_path`` is ``images/<email_id>/<file>``, relative to the output
    directory. The pipeline sets ``AnthropicExtractor.images_base_dir`` to that
    output dir, so resolution does not depend on the process cwd — critical for
    the eval harness, which writes artefacts to a TemporaryDirectory and would
    otherwise have every image raise FileNotFoundError and be silently skipped.

    Falls back, in order, to: the literal stored_path, then ``<cwd>/...`` (for
    runs where cwd happens to be the output dir).
    """
    candidates: list[Path] = []
    if base_dir is not None:
        candidates.append(Path(base_dir) / asset.stored_path)
    candidates.append(Path(asset.stored_path))
    candidates.append(Path("images") / asset.stored_path)
    for c in candidates:
        if c.exists():
            return c
    # return the most-likely candidate so the caller's read_bytes raises a
    # descriptive FileNotFoundError rather than a silent wrong-file read
    return candidates[0] if candidates else Path(asset.stored_path)


def _image_block_from_asset(asset: ImageAsset, base_dir: Path | None = None) -> dict:
    """Read a stored ImageAsset and build an Anthropic image content block."""
    path = _resolve_image_path(asset, base_dir)
    data = path.read_bytes()
    ext = path.suffix.lstrip(".").lower()
    media = _MEDIA_BY_EXT.get(ext, "image/jpeg")
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media,
            "data": base64.b64encode(data).decode("ascii"),
        },
    }


class AnthropicExtractor:
    """Real extractor backed by the Anthropic Messages API."""

    def __init__(self, settings: Settings, *, client=None):
        self.settings = settings
        self._client = client  # injected for testing; else lazy
        self._system_prompt = load_system_prompt()
        # The image store base dir (out_dir/images). The pipeline sets this
        # before calling extract so stored_path (relative to that root) resolves
        # regardless of the process cwd (reviewer finding 7). None => fall back
        # to cwd-relative resolution.
        self.images_base_dir: Path | None = None

    def _get_client(self):
        if self._client is None:
            import anthropic  # imported lazily so module load needs no network
            self._client = anthropic.Anthropic()
        return self._client

    def _build_messages(self, body_text: str, images: List[ImageAsset],
                        sender: "Sender | None" = None) -> list:
        # Attachment photos + rendered PDF pages; embedded PDF images only if
        # there are no rendered pages (SPEC §6.4). The selection lives in
        # select_images_for_extraction because the router's C3 coverage check
        # must iterate the exact same set (reviewer finding 3).
        from quote_intake.extractor import select_images_for_extraction
        chosen = select_images_for_extraction(images)

        content: list = []
        # Sender identity from the From header (FIX_TASKS task 4). Supplied as
        # a form-sourced input so the extractor can populate requester.name /
        # requester.email for sign-off-only bodies. Empty when the header is
        # absent or unparseable.
        if sender is not None and (sender.display_name or sender.email):
            parts = []
            if sender.display_name:
                parts.append(f"display name: {sender.display_name}")
            if sender.email:
                parts.append(f"address: {sender.email}")
            content.append({"type": "text",
                            "text": "From header (sender identity, source=form):\n"
                                    + "; ".join(parts)})
        # ``body_text`` arrives from the pipeline with a labelled
        # "Subject: ..." line ahead of the body when the email has a subject
        # (reviewer finding 12) — the label below reflects that.
        content.append({"type": "text", "text": f"Email (subject + body):\n{body_text}"})
        # Interleave a text identifier before each image block so the model can
        # emit the correct image_hash in photo_assessment (reviewer finding 7.2).
        # Without this the prompt demands hashes the model is never given, so
        # live photo_assessment entries can never be tied back to stored assets.
        for a in chosen:
            label = (f"Image {a.hash} (role={a.role.value}, "
                     f"source_file={a.source_file or 'n/a'}"
                     + (f", page={a.page}" if a.page is not None else "") + "):")
            content.append({"type": "text", "text": label})
            try:
                content.append(_image_block_from_asset(a, self.images_base_dir))
            except Exception as exc:
                log.info("skipping image %s for extraction: %s", a.stored_path, exc)
        return [{"role": "user", "content": content}]

    def extract(self, body_text: str, images: List[ImageAsset],
                sender: "Sender | None" = None) -> QuoteRequest:
        client = self._get_client()
        model = self.settings.extractor.model
        max_retries = self.settings.extractor.max_retries

        messages = self._build_messages(body_text, images, sender)
        last_error: str | None = None

        for attempt in range(max_retries + 1):
            prompt_messages = messages
            if last_error:
                # append the validation errors to the prompt and retry
                retry_content = list(messages[0]["content"]) + [
                    {"type": "text",
                     "text": f"Your previous response failed validation: "
                             f"{last_error}. Return ONLY valid JSON conforming "
                             f"to the schema."}
                ]
                prompt_messages = [{"role": "user", "content": retry_content}]

            resp = client.messages.create(
                model=model,
                max_tokens=4096,
                system=self._system_prompt,
                messages=prompt_messages,
            )
            text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            cleaned = _strip_code_fences(text)
            try:
                data = json.loads(cleaned)
                return QuoteRequest.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = str(exc)
                log.info("extraction validation failed (attempt %d): %s",
                         attempt + 1, last_error)

        # DECISION: second failure -> raise; pipeline routes to REVIEW with
        # review_reasons=["extraction_invalid"] (SPEC §6.4).
        raise ExtractionInvalidError(last_error or "extraction_invalid")
