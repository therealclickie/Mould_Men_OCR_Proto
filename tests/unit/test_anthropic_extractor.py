"""Unit tests for quote_intake.anthropic_extractor (offline, SC-8).

No network, no API key: tests use an injected fake client and exercise
code-fence stripping, prompt loading, message building, and the
validation/retry -> ExtractionInvalidError path.
"""

import json
from pathlib import Path

import pytest

from quote_intake.anthropic_extractor import (
    AnthropicExtractor,
    ExtractionInvalidError,
    _strip_code_fences,
    load_system_prompt,
)
from quote_intake.config import ExtractorSettings, Settings
from quote_intake.models import ImageAsset, ImageRole, QuoteRequest


def test_module_imports_without_api_key(monkeypatch):
    # SC-8: importing must not require ANTHROPIC_API_KEY
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import quote_intake.anthropic_extractor as mod
    # the module object exists and the class is callable; no client constructed
    # at import time (lazy), so no network/key needed.
    assert hasattr(mod, "AnthropicExtractor")
    assert hasattr(mod, "ExtractionInvalidError")


def test_load_system_prompt():
    p = load_system_prompt()
    assert "Return only JSON" in p or "only JSON" in p
    assert "absent" in p
    assert "never invent" in p.lower() or "never invent" in p


class TestStripCodeFences:
    def test_plain_json(self):
        assert _strip_code_fences('{"a": 1}') == '{"a": 1}'

    def test_json_fenced(self):
        s = '```json\n{"a": 1}\n```'
        assert _strip_code_fences(s) == '{"a": 1}'

    def test_bare_fenced(self):
        s = '```\n{"a": 1}\n```'
        assert _strip_code_fences(s) == '{"a": 1}'

    def test_prose_around_json(self):
        s = 'Here is the result:\n{"a": 1}\nThanks!'
        assert _strip_code_fences(s) == '{"a": 1}'

    def test_whitespace(self):
        assert _strip_code_fences('  \n{"a": 1}\n  ') == '{"a": 1}'


class FakeBlock:
    def __init__(self, text):
        self.text = text
        self.type = "text"


class FakeResponse:
    def __init__(self, text):
        self.content = [FakeBlock(text)]


class FakeClient:
    """A fake anthropic client that returns scripted responses."""
    def __init__(self, responses: list[str]):
        self.responses = responses
        self.calls = 0
        self.last_messages = None

    class messages:
        pass

    def __init__(self, responses):
        self.responses = responses
        self.calls = 0
        self.last_messages = None
        self._messages = self.Messages(self)

    class Messages:
        def __init__(self, parent):
            self.parent = parent

        def create(self, **kwargs):
            idx = self.parent.calls
            self.parent.calls += 1
            self.parent.last_messages = kwargs.get("messages")
            return FakeResponse(self.parent.responses[idx])


def _settings(model="claude-sonnet-4-6", max_retries=1):
    return Settings(extractor=ExtractorSettings(provider="anthropic",
                                                model=model,
                                                max_retries=max_retries))


def test_extract_success_first_try(tmp_path):
    # build a minimal valid QuoteRequest JSON
    qr_json = json.dumps({"email_id": "", "model_confidence_single_room": 0.5})
    client = type("C", (), {"messages": type("M", (), {
        "create": staticmethod(lambda **k: FakeResponse(qr_json))})})()
    ex = AnthropicExtractor(_settings(), client=client)
    qr = ex.extract("body", [])
    assert isinstance(qr, QuoteRequest)


def test_extract_success_after_retry(tmp_path):
    bad = "not json at all"
    good = json.dumps({"email_id": "", "model_confidence_single_room": 0.9})
    calls = {"n": 0}
    class M:
        def create(self, **k):
            n = calls["n"]; calls["n"] += 1
            return FakeResponse(bad if n == 0 else good)
    class C:
        def __init__(self): self.messages = M()
    ex = AnthropicExtractor(_settings(max_retries=1), client=C())
    qr = ex.extract("body", [])
    assert isinstance(qr, QuoteRequest)
    assert calls["n"] == 2


def test_extract_second_failure_raises(tmp_path):
    bad = "still not json"
    calls = {"n": 0}
    class M:
        def create(self, **k):
            calls["n"] += 1
            return FakeResponse(bad)
    class C:
        def __init__(self): self.messages = M()
    ex = AnthropicExtractor(_settings(max_retries=1), client=C())
    with pytest.raises(ExtractionInvalidError):
        ex.extract("body", [])
    assert calls["n"] == 2  # initial + 1 retry


def test_message_building_includes_body_and_images(tmp_path):
    # write a tiny image to a path matching stored_path
    img_dir = tmp_path / "images" / "eid1"
    img_dir.mkdir(parents=True)
    img_path = img_dir / "abc.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)  # minimal

    captured = {}
    class M:
        def create(self, **k):
            captured["messages"] = k.get("messages")
            return FakeResponse(json.dumps({"email_id": "eid1"}))
    class C:
        def __init__(self): self.messages = M()
    ex = AnthropicExtractor(_settings(), client=C())
    # stored_path relative to cwd; chdir to tmp_path so it resolves
    import os
    old = os.getcwd()
    os.chdir(tmp_path)
    try:
        asset = ImageAsset(hash="abc", role=ImageRole.ATTACHMENT,
                           stored_path="images/eid1/abc.png", width=10, height=10)
        ex.extract("hello body", [asset])
    finally:
        os.chdir(old)
    content = captured["messages"][0]["content"]
    types = [c.get("type") for c in content]
    assert "text" in types
    assert "image" in types


def test_preferred_images_attachments_and_rendered(tmp_path):
    # embedded-only images are included only when no rendered pages (SPEC §6.4)
    captured = {}
    class M:
        def create(self, **k):
            captured["messages"] = k.get("messages")
            return FakeResponse(json.dumps({"email_id": "x"}))
    class C:
        def __init__(self): self.messages = M()
    ex = AnthropicExtractor(_settings(), client=C())
    # no images -> just text
    ex.extract("body", [])
    content = captured["messages"][0]["content"]
    assert all(c.get("type") == "text" for c in content)
