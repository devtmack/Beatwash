# SPDX-License-Identifier: GPL-3.0-or-later
"""The live engine (music in, light states out)."""

from __future__ import annotations

from typing import Dict, Optional

from .core import ENERGY_MODES, KEY_LOOK, LOOKS, SPEEDS, LiveEngine, Settings
from .music import MusicSource, SimMusic

_engine: Optional[LiveEngine] = None


def build_engine(music_sources: Dict[str, MusicSource], settings_path=None) -> LiveEngine:
    global _engine
    _engine = LiveEngine(music_sources, settings_path=settings_path)
    return _engine


def sources(show) -> dict:
    """Show sources the control page can switch to, by name."""
    if _engine is None:
        return {}
    return {"live": lambda: _engine}


def current() -> Optional[LiveEngine]:
    return _engine


__all__ = ["LiveEngine", "Settings", "LOOKS", "KEY_LOOK", "SPEEDS", "ENERGY_MODES", "SimMusic", "build_engine", "sources", "current"]
