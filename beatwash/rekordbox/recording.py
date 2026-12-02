# SPDX-License-Identifier: GPL-3.0-or-later
"""An allowlisted, anonymized stream of the input and output of each reader poll."""

import hashlib
import json
import math
from pathlib import Path

from ..engine.music import SECTIONS
from .reader import RekordboxReader


class PollRecorder:
    def __init__(self, path: Path, hz: float):
        self.path = path
        self.period = 0.0 if hz == 50 else 1.0 / hz
        self.last = -math.inf
        self.summaries: dict[int, tuple] = {}

    def __enter__(self):
        self.stream = self.path.open("a", encoding="utf-8", buffering=1)
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def write(self, reader: RekordboxReader) -> None:
        now = reader.now()
        if now - self.last < self.period:
            return
        self.last = now
        decks = []
        if reader.state == "reading" and reader.table is not None:
            for r in reader.readings():
                path, track, grid = self.summaries.get(r.deck, ("", None, None))
                if path != r.anlz_path:
                    path = r.anlz_path
                    track, grid = self._summarize(reader, path)
                    self.summaries[r.deck] = (path, track, grid)
                bpm = r.raw_bpm
                decks.append({
                    "deck": r.deck, "playhead": r.raw_playhead,
                    "bpm": bpm if bpm is not None and math.isfinite(bpm) else None,
                    "loaded": r.loaded, "track": track, "grid": grid, "playing": r.playing,
                    "master": r.master, "beat": r.beat, "bar_beat": r.bar_beat,
                    "phrase": r.phrase if r.phrase in SECTIONS else "",
                })
        row = {"t": now, "state": reader.state,
               "raw_master": reader.raw_master if reader.state == "reading" else None,
               "sample_rate": reader.table.sample_rate if reader.table else None, "decks": decks}
        self.stream.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")

    @staticmethod
    def _summarize(reader: RekordboxReader, path: str) -> tuple:
        track, grid = None, None
        if path:
            track = hashlib.sha256(path.encode("utf-8")).hexdigest()[:8]
            facts = reader.library.get(path)
            if facts is not None:
                beats = facts.grid
                grid = {
                    "bpm": facts.bpm,
                    "beats": len(beats),
                    "first": beats[0].seconds if beats else None,
                    "last": beats[-1].seconds if beats else None,
                    "first_beat_in_bar": beats[0].beat_in_bar if beats else None,
                    "last_bpm": beats[-1].bpm if beats else None,
                    "phrases": [
                        {"section": p.section, "start_beat": p.start_beat, "beats": p.beats}
                        for p in facts.phrases if p.section in SECTIONS
                    ],
                }
        return track, grid
