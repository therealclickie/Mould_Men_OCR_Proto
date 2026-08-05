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


class Settings(BaseSettings):
    """Top-level settings, hydrated from config.yaml."""

    model_config = SettingsConfigDict(extra="ignore")

    extractor: ExtractorSettings = Field(default_factory=ExtractorSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    pdf: PdfSettings = Field(default_factory=PdfSettings)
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
