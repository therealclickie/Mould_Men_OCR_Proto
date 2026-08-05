"""Unit tests for quote_intake.config (settings + service_zone lookup)."""

import os

import pytest

from quote_intake.config import (
    Settings,
    find_config_path,
    load_settings,
    lookup_service_zone,
)
from quote_intake.models import ServiceZone


@pytest.fixture
def cfg() -> Settings:
    return load_settings()


# --- Settings loading ------------------------------------------------------


class TestSettings:
    def test_loads_default_config(self, cfg: Settings):
        assert cfg.extractor.model == "claude-sonnet-4-6"
        assert cfg.routing.shadow_mode is True
        assert cfg.routing.confidence_floor == 0.85
        assert cfg.pdf.render_dpi == 150
        assert cfg.pdf.max_pages == 15
        assert cfg.pdf.min_embedded_px == 64
        assert cfg.gst_rate == 0.10

    def test_shadow_mode_default_true(self, cfg: Settings):
        # SPEC §4 / SC-9: shadow mode is the default
        assert cfg.routing.shadow_mode is True

    def test_rate_card_has_all_room_types(self, cfg: Settings):
        # one entry per room enum (SPEC §9 rate_card)
        expected = {
            "bathroom", "bedroom", "kitchen", "living_dining", "laundry",
            "hallway", "study", "stairwell", "garage", "subfloor",
            "patio_sunroom", "windows_doors", "external_ceilings_eaves", "other",
        }
        assert expected.issubset(set(cfg.rate_card.keys()))

    def test_rate_card_severity_keys(self, cfg: Settings):
        for room, tiers in cfg.rate_card.items():
            assert set(tiers.keys()) == {"light", "moderate", "heavy"}, room

    def test_service_zones_loaded(self, cfg: Settings):
        assert "SEQ" in cfg.service_zones
        assert "GREATER_SYDNEY" in cfg.service_zones
        assert "GREATER_MELBOURNE" in cfg.service_zones

    def test_find_config_path_explicit(self, tmp_path):
        p = tmp_path / "c.yaml"
        p.write_text("gst_rate: 0.5\n", encoding="utf-8")
        assert find_config_path(str(p)) == p.resolve()

    def test_load_explicit_path_overrides(self, tmp_path):
        p = tmp_path / "c.yaml"
        p.write_text("gst_rate: 0.25\nrouting:\n  confidence_floor: 0.9\n",
                     encoding="utf-8")
        s = load_settings(str(p))
        assert s.gst_rate == 0.25
        assert s.routing.confidence_floor == 0.9

    def test_missing_config_file_yields_defaults(self, tmp_path):
        s = load_settings(str(tmp_path / "nonexistent.yaml"))
        assert s.routing.shadow_mode is True
        assert s.gst_rate == 0.10


# --- .env loading (FIX_TASKS task 3) ---------------------------------------


class TestDotenvLoading:
    def test_load_dotenv_sets_env_from_file(self, tmp_path, monkeypatch):
        # a .env in the repo root is loaded; absent env var gets set from file
        from quote_intake import config as cfgmod

        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        dotenv = tmp_path / ".env"
        dotenv.write_text("ANTHROPIC_API_KEY=sk-test-from-file\n", encoding="utf-8")
        # force the module to look at our tmp_path as the repo root
        monkeypatch.setattr(cfgmod, "_repo_root", lambda: tmp_path)
        cfgmod._DOTENV_LOADED = False
        cfgmod.load_dotenv()
        assert os.environ.get("ANTHROPIC_API_KEY") == "sk-test-from-file"

    def test_load_dotenv_does_not_override_existing_env(self, tmp_path, monkeypatch):
        # an explicit shell export must win over the .env file
        from quote_intake import config as cfgmod

        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-shell")
        dotenv = tmp_path / ".env"
        dotenv.write_text("ANTHROPIC_API_KEY=sk-from-file\n", encoding="utf-8")
        monkeypatch.setattr(cfgmod, "_repo_root", lambda: tmp_path)
        cfgmod._DOTENV_LOADED = False
        cfgmod.load_dotenv()
        assert os.environ.get("ANTHROPIC_API_KEY") == "sk-from-shell"

    def test_load_dotenv_missing_file_is_noop(self, tmp_path, monkeypatch):
        # SC-8: no .env and no exported key -> nothing set, no error
        from quote_intake import config as cfgmod

        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr(cfgmod, "_repo_root", lambda: tmp_path)
        cfgmod._DOTENV_LOADED = False
        cfgmod.load_dotenv()  # must not raise
        assert os.environ.get("ANTHROPIC_API_KEY") is None

    def test_load_dotenv_is_idempotent(self, tmp_path, monkeypatch):
        from quote_intake import config as cfgmod

        calls = {"n": 0}
        dotenv = tmp_path / ".env"
        dotenv.write_text("X=1\n", encoding="utf-8")
        monkeypatch.setattr(cfgmod, "_repo_root", lambda: tmp_path)

        import builtins
        real_import = builtins.__import__

        def counting_import(name, *a, **k):
            if name == "dotenv":
                calls["n"] += 1
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", counting_import)
        cfgmod._DOTENV_LOADED = False
        cfgmod.load_dotenv()
        first = calls["n"]
        cfgmod.load_dotenv()  # cached; should not re-import dotenv
        assert calls["n"] == first


# --- Service zone lookup ---------------------------------------------------


class TestServiceZone:
    def test_seq_in_range(self, cfg: Settings):
        assert lookup_service_zone("4000", cfg) == ServiceZone.SEQ
        assert lookup_service_zone("4100", cfg) == ServiceZone.SEQ

    def test_seq_boundary_lo(self, cfg: Settings):
        # 4000 is the low boundary of the first SEQ range
        assert lookup_service_zone("4000", cfg) == ServiceZone.SEQ

    def test_seq_boundary_hi(self, cfg: Settings):
        # 4179 is the high boundary of the first SEQ range
        assert lookup_service_zone("4179", cfg) == ServiceZone.SEQ

    def test_just_outside_seq_range(self, cfg: Settings):
        # 4180 is just above the 4000-4179 range -> not in SEQ
        assert lookup_service_zone("4180", cfg) != ServiceZone.SEQ

    def test_greater_sydney(self, cfg: Settings):
        assert lookup_service_zone("2000", cfg) == ServiceZone.GREATER_SYDNEY
        assert lookup_service_zone("2200", cfg) == ServiceZone.GREATER_SYDNEY

    def test_greater_melbourne(self, cfg: Settings):
        assert lookup_service_zone("3000", cfg) == ServiceZone.GREATER_MELBOURNE
        assert lookup_service_zone("3207", cfg) == ServiceZone.GREATER_MELBOURNE

    def test_toowoomba_out_of_zone(self, cfg: Settings):
        # SPEC §11 fixture 10: Toowoomba 4350 is regional -> REVIEW
        assert lookup_service_zone("4350", cfg) == ServiceZone.OUT_OF_ZONE

    def test_unknown_postcode(self, cfg: Settings):
        assert lookup_service_zone(None, cfg) == ServiceZone.UNKNOWN
        assert lookup_service_zone("", cfg) == ServiceZone.UNKNOWN

    def test_non_digit_postcode(self, cfg: Settings):
        assert lookup_service_zone("ABC", cfg) == ServiceZone.UNKNOWN

    def test_strips_whitespace(self, cfg: Settings):
        assert lookup_service_zone(" 4000 ", cfg) == ServiceZone.SEQ

    def test_second_seq_range(self, cfg: Settings):
        # 4205-4275 is the second SEQ range
        assert lookup_service_zone("4205", cfg) == ServiceZone.SEQ
        assert lookup_service_zone("4275", cfg) == ServiceZone.SEQ
