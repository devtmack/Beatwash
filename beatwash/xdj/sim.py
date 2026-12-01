# SPDX-License-Identifier: GPL-3.0-or-later
"""A pretend XDJ-XZ: two decks, real rekordbox-style phrase data, and a DJ who mixes.

It writes masked PSSI analysis files like an exported USB stick and reads them back
through the same parser as the real link, and uses the same deck-following logic.
So the phrase reading, the deck handover during mixes and the link-drop fallback all
get exercised without the hardware.
"""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..engine.music import MusicSource, MusicState, TrackInfo
from ..engine.intensity import rate_intensity
from .anlz import (RawPhrase, SongStructure, build_anlz, build_pssi, build_pwv3, read_structure,
                   read_waveform, to_phrases)
from .decks import Deck, DeckFollower, deck_to_music

# (title, artist, key, bpm, mood, [(bars, kind)], genre, drop lift)  kinds follow rekordbox:
# high mood 1 Intro, 2 Up, 3 Down, 5 Chorus, 6 Outro; mid/low mood 2-7 Verse, 8 Bridge,
# 9 Chorus. "drop lift" is how much louder the synthetic waveform makes the drops.
TRACKS = [
    ("Example Track A", "Sim Artist", "8A", 126.0, "high",
     [(16, 1), (16, 2), (16, 5), (8, 3), (8, 2), (16, 5), (16, 6)], "Tech House", 0.2),
    ("Example Track B", "Sim Artist", "9A", 128.0, "mid",
     [(16, 1), (32, 2), (16, 9), (8, 8), (16, 3), (16, 9), (8, 10)], "House", 0.1),
    ("Example Track C", "Sim Artist", "4A", 124.0, "high",
     [(8, 1), (16, 2), (24, 5), (16, 3), (8, 2), (24, 5), (8, 6)], "Dubstep", 0.3),
    ("Example Track D", "Sim Artist", "5B", 104.0, "low",
     [(16, 1), (16, 2), (16, 9), (16, 3), (8, 8), (16, 9), (8, 10)], "Deep House", 0.03),
]
WAVE_RATE = 150.0
_SECTION_LEVEL = {"intro": 0.45, "groove": 0.55, "build": 0.55, "break": 0.35, "outro": 0.4}


def synth_wave(phrases, bpm: float, lift: float, seed: int = 0) -> bytes:
    """A PWV3-style waveform: a kick at every beat over a bed whose level follows the
    section, with the drops ``lift`` louder (and brighter) than a groove."""
    rng = random.Random(seed)
    per_beat = WAVE_RATE * 60.0 / bpm
    out = bytearray()
    for p in phrases:
        base = 0.55 + lift if p.section == "drop" else _SECTION_LEVEL.get(p.section, 0.5)
        white = 5 if p.section == "drop" and lift > 0.15 else 3
        for i in range(int(p.beats * per_beat)):
            ph = (i / per_beat) % 1.0
            kick = 0.25 * max(0.0, 1 - ph * 6) if p.section != "break" else 0.0
            h = max(0.0, min(1.0, base * 0.8 + kick + rng.uniform(-0.04, 0.04)))
            out.append((white << 5) | int(round(h * 31)))
    return bytes(out)


def write_track(folder: Path, mood: str, layout: List[Tuple[int, int]], bpm: float = 0.0,
                lift: Optional[float] = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    phrases, beat = [], 1
    for i, (bars, kind) in enumerate(layout):
        # rekordbox marks a one-bar drum fill at the end of most phrases; leave the last one bare
        fill = beat + bars * 4 - 4 if i + 1 < len(layout) else 0
        phrases.append((beat, kind, fill))
        beat += bars * 4
    path = folder / "ANLZ0000.EXT"
    tags = [build_pssi(mood, beat, phrases, masked=True)]
    if bpm and lift is not None:
        s = SongStructure(mood, beat, 0, [RawPhrase(i + 1, b, k, 1 if f else 0, f)
                                          for i, (b, k, f) in enumerate(phrases)])
        tags.append(build_pwv3(synth_wave(to_phrases(s), bpm, lift, seed=len(phrases))))
    path.write_bytes(build_anlz(tags))
    return path


class XdjSim(MusicSource):
    """Two decks. Each track plays for most of its length, the next one starts on the other
    deck 16 bars before the end and the faders swap 8 bars later."""

    name = "xdj"

    def __init__(self, folder: Path, t0: Optional[float] = None, drop_link_every: float = 0.0,
                 seed: int = 1) -> None:
        self.t0 = time.monotonic() if t0 is None else t0
        self.rng = random.Random(seed)
        self.tracks = []
        for i, (title, artist, key, bpm, mood, layout, genre, lift) in enumerate(TRACKS):
            ext = write_track(folder / f"sim-{i}", mood, layout, bpm, lift)
            s = read_structure(ext)
            phrases = to_phrases(s)
            length = phrases[-1].start_beat + phrases[-1].beats
            info = TrackInfo(title, artist, key, mood=s.mood, genre=genre, bpm=bpm, track_id=str(i + 1))
            rate_intensity(info, phrases, read_waveform(ext))
            self.tracks.append((info, bpm, phrases, length))
        self.follower = DeckFollower()
        self.drop_link_every = drop_link_every
        self.status = "Simulated XDJ-XZ"
        self.connected = True
        self._schedule = self._plan()

    def _plan(self):
        """[(start_time, track index, deck)] for a long set, back to back with overlaps."""
        plan, t, deck = [], 0.0, 1
        for k in range(200):
            idx = k % len(self.tracks)
            info, bpm, phrases, length = self.tracks[idx]
            plan.append((t, idx, deck))
            t += (length - 64) * 60.0 / bpm      # next track starts 16 bars before this ends
            deck = 2 if deck == 1 else 1
        return plan

    def decks(self, now: float) -> Dict[int, Deck]:
        el = now - self.t0
        out: Dict[int, Deck] = {}
        for i, (start, idx, deck_n) in enumerate(self._schedule):
            info, bpm, phrases, length = self.tracks[idx]
            beat = (el - start) * bpm / 60.0
            if beat < 0 or beat >= length:
                continue
            nxt_start = self._schedule[i + 1][0] if i + 1 < len(self._schedule) else 1e18
            # incoming deck's fader comes up 8 bars after it starts; outgoing drops then too
            on_air = not (beat < 32 and i > 0) and (el < nxt_start + 32 * 60.0 / bpm)
            out[deck_n] = Deck(player=deck_n, playing=True, on_air=on_air, master=on_air,
                               bpm=bpm, beat=beat, beat_in_bar=int(beat) % 4, track=TrackInfo(**{**vars(info), "intensity_why": list(info.intensity_why)}),
                               phrases=phrases, track_key=(deck_n, "usb", idx))
        return out

    def state(self, now: Optional[float] = None) -> MusicState:
        now = time.monotonic() if now is None else now
        if self.drop_link_every and (now - self.t0) % self.drop_link_every > self.drop_link_every - 20:
            self.connected = False
            self.status = "Simulated link drop"
            return MusicState(source="xdj")
        self.connected = True
        self.status = "Simulated XDJ-XZ"
        deck = self.follower.pick(self.decks(now))
        return deck_to_music(deck)

    def describe(self) -> dict:
        return {"name": self.name, "status": self.status, "connected": self.connected, "simulated": True}
