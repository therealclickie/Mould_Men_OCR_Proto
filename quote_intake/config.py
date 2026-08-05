"""Configuration loading (SPEC §9).

`Settings` is a pydantic-settings model hydrated from config.yaml. The YAML
path is resolved via, in order: the ``--config`` CLI flag, the
``QUOTE_INTAKE_CONFIG`` env var, or the default ``config.yaml`` next to the
repo root.

`lookup_service_zone(postcode)` is the deterministic postcode → ServiceZone
mapper (SPEC §6.4: service_zone is computed in code, never asked of the LLM).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from quote_intake.models import ServiceZone

# --- .env loading (FIX_TASKS task 3) ---------------------------------------
# The pipeline must not depend on a session environment variable: load
# ANTHROPIC_API_KEY (and any other vars) from a .env file in the repo root if
# present. python-dotenv's load_dotenv only sets env vars that are not already
# defined, so an explicit export still wins. SC-8 still holds: with no .env and
# no exported key, nothing is set and the offline suite stays green.

_DOTENV_LOADED = False


def _repo_root() -> Path:
    """Repo root = parent of the quote_intake package directory."""
    return Path(__file__).resolve().parent.parent


def load_dotenv(force: bool = False) -> None:
    """Load variables from a .env file at the repo root into os.environ.

    Idempotent across ``load_settings`` calls unless ``force=True``. Existing
    environment variables are NOT overridden (dotenv default), so an explicit
    shell export takes precedence over the file. Missing .env is a no-op — the
    offline CI suite has no .env and no key, and remains green (SC-8).
    """
    global _DOTENV_LOADED
    if _DOTENV_LOADED and not force:
        return
    env_path = _repo_root() / ".env"
    if env_path.exists():
        try:
            from dotenv import load_dotenv as _ld
            _ld(env_path, override=False)
        except Exception:
            # dotenv is a soft dep at runtime; if it's somehow absent, fall
            # back to a no-op so config loading never fails for lack of it.
            pass
    _DOTENV_LOADED = True


# --- Sub-settings models ---------------------------------------------------


class ExtractorSettings(BaseModel):
    provider: str = "fake"  # default to fake so CI needs no API key
    model: str = "claude-sonnet-4-6"
    max_retries: int = 1


class RoutingSettings(BaseModel):
    shadow_mode: bool = True  # SPEC §4: ALWAYS true until agreement reviewed
    confidence_floor: float = 0.85


class PdfSettings(BaseModel):
    render_dpi: int = 150
    max_pages: int = 15
    min_embedded_px: int = 64


class EvalSettings(BaseModel):
    # SC-6 is only meaningful when the extractor actually produced extractions
    # for the fixtures the safety gate covers. If the extraction success rate
    # falls below this floor, SC-6 must be reported INVALID/UNMEASURED rather
    # than PASS — otherwise every extraction failing to REVIEW with zero
    # AUTO_PUSH would pass vacuously (FIX_TASKS task 5).
    sc6_min_extraction_success_rate: float = 0.5


class Settings(BaseSettings):
    """Top-level settings, hydrated from config.yaml."""

    model_config = SettingsConfigDict(extra="ignore")

    extractor: ExtractorSettings = Field(default_factory=ExtractorSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    pdf: PdfSettings = Field(default_factory=PdfSettings)
    eval: EvalSettings = Field(default_factory=EvalSettings)
    # zone name -> list of "lo-hi" inclusive postcode ranges
    service_zones: Dict[str, List[str]] = Field(default_factory=dict)
    # room_type -> {severity: price}
    rate_card: Dict[str, Dict[str, int]] = Field(default_factory=dict)
    gst_rate: float = 0.10


# --- Locating the config file ---------------------------------------------


def default_config_path() -> Path:
    """config.yaml at the repo root (parent of the quote_intake package)."""
    here = Path(__file__).resolve().parent
    return here.parent / "config.yaml"


def find_config_path(explicit: Optional[str] = None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("QUOTE_INTAKE_CONFIG")
    if env:
        return Path(env).resolve()
    return default_config_path()


# --- Loading ---------------------------------------------------------------


def load_settings(explicit_path: Optional[str] = None) -> Settings:
    """Load Settings from config.yaml (or env-overridden path)."""
    load_dotenv()
    path = find_config_path(explicit_path)
    data: dict = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    return Settings(**data)


# --- Postcode → ServiceZone lookup ----------------------------------------


def _parse_ranges(ranges: List[str]) -> List[tuple[int, int]]:
    """Parse "lo-hi" inclusive postcode strings into (lo, hi) int tuples."""
    out: List[tuple[int, int]] = []
    for r in ranges:
        if "-" not in r:
            # single postcode
            try:
                v = int(r)
                out.append((v, v))
            except ValueError:
                continue
            continue
        lo_s, hi_s = r.split("-", 1)
        try:
            lo, hi = int(lo_s.strip()), int(hi_s.strip())
            out.append((lo, hi))
        except ValueError:
            continue
    return out


def lookup_service_zone(postcode: Optional[str], settings: Settings) -> ServiceZone:
    """Map an Australian postcode to a ServiceZone via the config lookup table.

    Returns OUT_OF_ZONE for a valid postcode not in any zone, and UNKNOWN for
    a missing/unparseable postcode. Boundary postcodes are inclusive.
    """
    if not postcode:
        return ServiceZone.UNKNOWN
    pc = "".join(c for c in postcode if c.isdigit())
    if not pc:
        return ServiceZone.UNKNOWN
    try:
        pc_int = int(pc)
    except ValueError:
        return ServiceZone.UNKNOWN

    for zone_name, ranges in settings.service_zones.items():
        parsed = _parse_ranges(ranges)
        for lo, hi in parsed:
            if lo <= pc_int <= hi:
                try:
                    return ServiceZone(zone_name)
                except ValueError:
                    return ServiceZone.UNKNOWN
    return ServiceZone.OUT_OF_ZONE
