# SPDX-License-Identifier: GPL-3.0-or-later
"""What the engine knows about the music right now, whatever it came from."""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from typing import List, Optional

# Song sections the engine reacts to. rekordbox phrase names map onto these
# (Intro, Up/Build, Chorus/Drop, Down/Break, Outro) and audio analysis guesses them.
SECTIONS = ("intro", "groove", "build", "drop", "break", "outro")


@dataclass
class TrackInfo:
    title: str = ""
    artist: str = ""
    key: str = ""
    deck: str = ""
    mood: str = ""          # rekordbox track mood: high | mid | low ("" = unknown)
    genre: str = ""
    bpm: float = 0.0        # the track's own tempo (before the pitch fader)
    intensity: Optional[float] = None    # 0 soft .. 1 harsh, see engine.intensity
    intensity_why: List[str] = field(default_factory=list)
    track_id: str = ""      # rekordbox id on its media ("" = unknown); cue timelines are filed by it


@dataclass
class Phrase:
    section: str       # one of SECTIONS
    start_beat: float  # beat number where it starts
    beats: float       # length in beats
    fill_start: Optional[float] = None   # beat where rekordbox marks a drum fill into the next phrase


@dataclass
class MusicState:
    source: str = "none"        # "audio", "xdj", "rekordbox", "sim"
    playing: bool = False
    bpm: float = 0.0
    beat: float = 0.0           # beats since an arbitrary start; integer part = beat number
    beats_per_bar: int = 4
    energy: float = 0.0         # 0..1, smoothed loudness of the music
    kick: float = 0.0           # 0..1, low-end punch on the current beat
    section: str = "groove"
    section_start: float = 0.0  # beat number where the current section started
    section_beats: float = 0.0  # its length, 0 if unknown
    next_section: str = ""
    beats_to_next: Optional[float] = None
    beats_to_drop: Optional[float] = None
    confidence: float = 0.0     # how sure the source is about tempo and phase
    section_confidence: float = 1.0   # how sure it is about the section (phrases: sure; room audio: a guess)
    in_fill: bool = False       # inside a drum fill leading into the next phrase
    live_audio: bool = False    # energy and kick come from the live sound input
    track: TrackInfo = field(default_factory=TrackInfo)
    phrases: List[Phrase] = field(default_factory=list)

    # ------------------------------------------------------------- helpers
    @property
    def phase(self) -> float:
        """0..1 position inside the current beat."""
        return self.beat - math.floor(self.beat)

    @property
    def beat_in_bar(self) -> int:
        return int(math.floor(self.beat)) % self.beats_per_bar

    @property
    def bar(self) -> int:
        return int(math.floor(self.beat)) // self.beats_per_bar

    @property
    def section_progress(self) -> float:
        if self.section_beats <= 0:
            return 0.0
        return max(0.0, min(1.0, (self.beat - self.section_start) / self.section_beats))

    def seconds(self, beats: Optional[float]) -> Optional[float]:
        if beats is None or self.bpm <= 0:
            return None
        return beats * 60.0 / self.bpm

    def to_dict(self) -> dict:
        d = asdict(self)
        d["phase"] = self.phase
        d["bar"] = self.bar
        d["beat_in_bar"] = self.beat_in_bar
        d["section_progress"] = self.section_progress
        d["seconds_to_drop"] = self.seconds(self.beats_to_drop)
        d["seconds_to_next"] = self.seconds(self.beats_to_next)
        d["phrases"] = [asdict(p) for p in self.phrases]
        return d


def place_in_phrases(m: MusicState) -> None:
    """Fill section / next / countdown fields from ``m.phrases`` and ``m.beat``."""
    if not m.phrases:
        return
    cur = None
    for i, p in enumerate(m.phrases):
        if p.start_beat <= m.beat < p.start_beat + p.beats:
            cur = i
            break
    if cur is None:
        return
    p = m.phrases[cur]
    m.section, m.section_start, m.section_beats = p.section, p.start_beat, p.beats
    if cur + 1 < len(m.phrases):
        nxt = m.phrases[cur + 1]
        m.next_section = nxt.section
        m.beats_to_next = nxt.start_beat - m.beat
    else:
        m.next_section, m.beats_to_next = "", None
    m.in_fill = p.fill_start is not None and m.beat >= p.fill_start
    m.beats_to_drop = None
    if p.section != "drop":
        for q in m.phrases[cur + 1:]:
            if q.section == "drop":
                m.beats_to_drop = q.start_beat - m.beat
                break


class MusicSource:
    """Anything that can say where we are in the music."""

    name = "none"

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def state(self, now: Optional[float] = None) -> MusicState:
        return MusicState()

    def describe(self) -> dict:
        return {"name": self.name}


class SimMusic(MusicSource):
    """A made-up dance track that loops: for building and testing without any music."""

    name = "sim"
    LAYOUT = [("intro", 16), ("groove", 16), ("build", 8), ("drop", 16), ("break", 8),
              ("build", 8), ("drop", 16), ("outro", 8)]      # in bars

    def __init__(self, bpm: float = 126.0, title: str = "Simulated track", artist: str = "Beatwash",
                 key: str = "8A", t0: Optional[float] = None) -> None:
        self.bpm = bpm
        self.t0 = time.monotonic() if t0 is None else t0
        self.track = TrackInfo(title, artist, key, "sim", mood="high")
        self.phrases: List[Phrase] = []
        b = 0.0
        for i, (section, bars) in enumerate(self.LAYOUT):
            fill = b + bars * 4.0 - 4 if i + 1 < len(self.LAYOUT) else None
            self.phrases.append(Phrase(section, b, bars * 4.0, fill))
            b += bars * 4.0
        self.length = b

    def state(self, now: Optional[float] = None) -> MusicState:
        now = time.monotonic() if now is None else now
        beat = ((now - self.t0) * self.bpm / 60.0) % self.length
        m = MusicState(source="sim", playing=True, bpm=self.bpm, beat=beat, confidence=1.0,
                       track=self.track, phrases=self.phrases)
        place_in_phrases(m)
        level = {"intro": .35, "groove": .6, "build": .5 + .4 * m.section_progress, "drop": .95,
                 "break": .25, "outro": .35}[m.section]
        m.energy = level
        m.kick = 0.0 if m.section in ("break",) or (m.section == "build" and m.section_progress > .75) \
            else math.exp(-m.phase * 6) * level
        return m
