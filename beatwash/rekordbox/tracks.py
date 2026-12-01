# SPDX-License-Identifier: GPL-3.0-or-later
"""What the ANLZ files say about a loaded track: beat grid, phrases, song file, and a
title and artist taken from the file name. rekordbox writes these files itself
(``%APPDATA%/Pioneer/rekordbox/share/PIONEER/USBANLZ``); nothing here opens the encrypted
library database.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Dict, List, Optional

from ..engine.music import Phrase
from ..xdj.anlz import GridBeat, read_grid, read_song_path, read_structure, to_phrases

ANLZ_RE = re.compile(r"ANLZ\d{4}\.DAT$", re.IGNORECASE)


def looks_like_anlz(path: str) -> bool:
    return bool(path) and len(path) < 520 and bool(ANLZ_RE.search(path)) and path.isprintable()


@dataclass
class TrackFacts:
    anlz_path: str
    song_path: str = ""
    title: str = ""
    artist: str = ""
    grid: List[GridBeat] = field(default_factory=list)
    phrases: List[Phrase] = field(default_factory=list)
    mood: str = ""

    @property
    def seconds(self) -> float:
        return self.grid[-1].seconds + 60.0 / max(1.0, self.grid[-1].bpm) if self.grid else 0.0

    @property
    def bpm(self) -> float:
        """The track's main tempo: the most common grid tempo."""
        if not self.grid:
            return 0.0
        counts: Dict[float, int] = {}
        for b in self.grid:
            counts[b.bpm] = counts.get(b.bpm, 0) + 1
        return max(counts, key=counts.get)

    def bpm_at(self, seconds: float) -> float:
        if not self.grid:
            return 0.0
        i = max(0, bisect.bisect_right([b.seconds for b in self.grid], seconds) - 1)
        return self.grid[i].bpm

    def beat_at(self, seconds: float) -> tuple:
        """(0-based fractional beat, 0-based beat in bar) at a time in the track."""
        g = self.grid
        if not g:
            return 0.0, 0
        times = [b.seconds for b in g]
        i = bisect.bisect_right(times, seconds) - 1
        if i < 0:
            first = 60.0 / max(1.0, g[0].bpm)
            return max(0.0, (seconds - g[0].seconds) / first), 0
        if i + 1 < len(g):
            span = max(1e-6, g[i + 1].seconds - g[i].seconds)
            return i + min(0.999, (seconds - g[i].seconds) / span), (g[i].beat_in_bar - 1) % 4
        # past the last grid beat (rekordbox's grid can stop before the audio does): keep
        # counting at the last tempo so bars still move
        extra = (seconds - g[i].seconds) / (60.0 / max(1.0, g[i].bpm))
        return i + extra, (g[i].beat_in_bar - 1 + int(extra)) % 4


def title_artist(song_path: str) -> tuple:
    stem = PureWindowsPath(song_path).stem if song_path else ""
    m = re.match(r"^\s*(?:\d+[\s.\-_]+)?(.+?)\s+-\s+(.+)$", stem)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    return stem, ""


class TrackLibrary:
    """Reads and caches TrackFacts per ANLZ path."""

    def __init__(self, check_files: bool = True):
        self.check_files = check_files
        self._cache: Dict[str, Optional[TrackFacts]] = {}

    def exists(self, anlz_path: str) -> bool:
        return looks_like_anlz(anlz_path) and (not self.check_files or Path(anlz_path).is_file())

    def get(self, anlz_path: str) -> Optional[TrackFacts]:
        if anlz_path in self._cache:
            return self._cache[anlz_path]
        facts = None
        if looks_like_anlz(anlz_path):
            p = Path(anlz_path)
            try:
                facts = TrackFacts(anlz_path, grid=read_grid(p), song_path=read_song_path(p))
                facts.title, facts.artist = title_artist(facts.song_path)
                ext = p.with_suffix(".EXT")
                if not ext.exists():
                    ext = p.with_suffix(".ext")
                if ext.exists():
                    s = read_structure(ext)
                    if s:
                        facts.phrases, facts.mood = to_phrases(s), s.mood
            except (OSError, ValueError, IndexError):
                facts = None
        if len(self._cache) > 8192:
            self._cache.clear()
        self._cache[anlz_path] = facts
        return facts
