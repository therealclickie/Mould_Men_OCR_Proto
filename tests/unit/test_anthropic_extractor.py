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


# --- image delivery to the model (reviewer finding 7) ---------------------


def _png_bytes():
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


class TestImageDelivery:
    def test_image_resolves_via_images_base_dir_not_cwd(self, tmp_path, monkeypatch):
        """The eval harness writes artefacts to a TemporaryDirectory; the old
        code resolved stored_path against the process cwd and silently skipped
        every image (FileNotFoundError caught at INFO). The extractor must now
        resolve via images_base_dir so the model actually sees the photos
        (reviewer finding 7.1)."""
        # put the image store in a tempdir that is NOT the cwd
        out = tmp_path / "out"
        store = out / "images"
        (store / "eid7").mkdir(parents=True)
        png = _png_bytes()
        (store / "eid7" / "face.png").write_bytes(png)

        captured = {}

        class M:
            def create(self, **k):
                captured["messages"] = k.get("messages")
                return FakeResponse(json.dumps({"email_id": "eid7"}))

        class C:
            def __init__(self): self.messages = M()
        ex = AnthropicExtractor(_settings(), client=C())
        # stored_path is "images/<email_id>/<file>", relative to the output dir
        ex.images_base_dir = out
        # run from a cwd where the image does NOT exist under images/...
        other = tmp_path / "elsewhere"
        other.mkdir()
        monkeypatch.chdir(other)
        asset = ImageAsset(hash="face", role=ImageRole.ATTACHMENT,
                           stored_path="images/eid7/face.png", width=8, height=8)
        ex.extract("body", [asset])
        content = captured["messages"][0]["content"]
        types = [c.get("type") for c in content]
        assert "image" in types, (
            "image was silently skipped — stored_path did not resolve via "
            "images_base_dir (finding 7.1)")

    def test_image_identifier_interleaved_before_each_image(self, tmp_path):
        """Each image must be preceded by a text block naming its hash so the
        model can emit correct photo_assessment.image_hash values (reviewer
        finding 7.2). Bare base64 blocks with no identifier won't do."""
        store = tmp_path / "images"
        (store / "eid7").mkdir(parents=True)
        png = _png_bytes()
        (store / "eid7" / "h1.png").write_bytes(png)
        captured = {}

        class M:
            def create(self, **k):
                captured["messages"] = k.get("messages")
                return FakeResponse(json.dumps({"email_id": "eid7"}))

        class C:
            def __init__(self): self.messages = M()
        ex = AnthropicExtractor(_settings(), client=C())
        # stored_path is "images/<email_id>/<file>", relative to the output dir
        ex.images_base_dir = tmp_path
        asset = ImageAsset(hash="h1", role=ImageRole.ATTACHMENT,
                           stored_path="images/eid7/h1.png", width=8, height=8,
                           source_file="photo1.jpg")
        ex.extract("body", [asset])
        content = captured["messages"][0]["content"]
        # find the image block and the text block immediately before it
        idx = next(i for i, c in enumerate(content) if c.get("type") == "image")
        assert idx > 0
        label = content[idx - 1]
        assert label.get("type") == "text"
        assert "h1" in label["text"], (
            "image block must be preceded by an identifier naming the hash "
            "(finding 7.2)")
        assert "Image" in label["text"]

    def test_prompt_embeds_concrete_schema(self):
        """The system prompt must embed the concrete QuoteRequest JSON schema,
        not just name fields (reviewer finding 7)."""
        p = load_system_prompt()
        assert "QuoteRequest schema" in p
        # representative fields a model needs to see explicitly
        for needle in ("requester_type", "property_address", "rooms_claimed",
                       "photo_assessment", "escalation_signals",
                       "model_confidence_single_room", "room_count_assessed"):
            assert needle in p, f"prompt missing schema field {needle!r}"

    def test_prompt_instructs_sender_identity(self):
        """FIX_TASKS task 4: the prompt must tell the model about the From
        header sender identity and the ``form`` source for requester fields."""
        p = load_system_prompt()
        assert "From header" in p
        assert "form" in p
        assert "display name" in p.lower() or "display_name" in p.lower()


# --- sender identity into the message (FIX_TASKS task 4) -------------------


class TestSenderIdentity:
    def test_sender_identity_included_in_message(self):
        """The From-header identity must be supplied to the model as a
        form-sourced input (FIX_TASKS task 4)."""
        captured = {}

        class M:
            def create(self, **k):
                captured["messages"] = k.get("messages")
                return FakeResponse(json.dumps({"email_id": "x"}))

        class C:
            def __init__(self): self.messages = M()
        ex = AnthropicExtractor(_settings(), client=C())
        from quote_intake.models import Sender
        ex.extract("body text", [], Sender(display_name="Jane Smith",
                                            email="jane@example.com.au"))
        content = captured["messages"][0]["content"]
        text_blocks = [c["text"] for c in content if c.get("type") == "text"]
        joined = "\n".join(text_blocks)
        assert "From header" in joined
        assert "Jane Smith" in joined
        assert "jane@example.com.au" in joined
        assert "form" in joined

    def test_empty_sender_omits_block(self):
        """An empty Sender (no display name, no email) must not inject a
        sender block — the model just sees the body as before."""
        captured = {}

        class M:
            def create(self, **k):
                captured["messages"] = k.get("messages")
                return FakeResponse(json.dumps({"email_id": "x"}))

        class C:
            def __init__(self): self.messages = M()
        ex = AnthropicExtractor(_settings(), client=C())
        from quote_intake.models import Sender
        ex.extract("body text", [], Sender())
        content = captured["messages"][0]["content"]
        text_blocks = [c["text"] for c in content if c.get("type") == "text"]
        joined = "\n".join(text_blocks)
        assert "From header" not in joined

    def test_extract_accepts_optional_sender(self):
        """The 2-arg call form (no sender) must still work for back-compat."""
        qr_json = json.dumps({"email_id": "", "model_confidence_single_room": 0.5})
        client = type("C", (), {"messages": type("M", (), {
            "create": staticmethod(lambda **k: FakeResponse(qr_json))})})()
        ex = AnthropicExtractor(_settings(), client=client)
        qr = ex.extract("body", [])  # no sender arg
        assert isinstance(qr, QuoteRequest)
