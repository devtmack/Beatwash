# SPDX-License-Identifier: GPL-3.0-or-later
"""How hard a track should be lit: one score per track, 0 (soft) to 1 (harsh).

It comes from what is known before the track plays:

- rekordbox's track mood (high / mid / low) from the phrase analysis,
- the track's own BPM,
- the genre tag, when the stick has one,
- the waveform rekordbox stores on the stick (PWV3, 150 values a second): how much louder
  the drops are than the rest of the track, how punchy they are, and how bright (busy
  high end) they are.

The engine uses the score to decide whether builds and drops strobe, to lean scene choice
toward gentler or harder looks, and to soften the drop hit. The energy knob still wins:
Chill never strobes, Peak always does.

The waveform weights are a first guess from how rekordbox draws typical tracks. Real
tracks may need them nudged; ``describe`` lists every reason so that is easy to see.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

WAVE_RATE = 150.0           # PWV3 entries per second

SOFT_BELOW = 0.4
HARD_FROM = 0.68

_MOOD_BASE = {"high": 0.6, "mid": 0.45, "low": 0.3}

_HARD_GENRES = ("dubstep", "riddim", "drum", "dnb", "d&b", "jungle", "trap", "hardstyle", "hardcore",
                "techno", "bass", "edm", "electro", "big room", "bigroom", "psytrance", "hard", "breakbeat",
                "moombah", "metal", "rock", "phonk")
_SOFT_GENRES = ("deep", "chill", "lofi", "lo-fi", "ambient", "r&b", "rnb", "soul", "jazz", "acoustic",
                "downtempo", "lounge", "ballad", "folk", "country", "funk", "disco", "reggae", "afro")


@dataclass
class WaveStats:
    drop_loud: float        # 0..1 mean height in the drops
    rest_loud: float        # 0..1 mean height elsewhere
    punch: float            # 0..1 how much the level jumps entry to entry in the drops
    bright: float           # 0..1 mean whiteness in the drops


@dataclass
class Intensity:
    score: float
    why: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return label(self.score)


def label(score: float) -> str:
    return "Soft" if score < SOFT_BELOW else ("Hard" if score >= HARD_FROM else "Medium")


def wave_stats(wave: bytes, phrases: Sequence, bpm: float, rate: float = WAVE_RATE) -> Optional[WaveStats]:
    """Loudness of the drops against the rest. ``phrases`` are engine Phrases (0-based
    beats); beat 0 is taken as the start of the file, close enough at phrase scale."""
    if not wave or bpm <= 0 or not phrases:
        return None
    per_beat = rate * 60.0 / bpm
    heights = [b & 0x1F for b in wave]
    white = [b >> 5 for b in wave]
    hot: List[int] = []
    rest: List[int] = []
    for p in phrases:
        a = int(p.start_beat * per_beat)
        b = min(len(heights), int((p.start_beat + p.beats) * per_beat))
        if a >= b:
            continue
        if p.section == "drop":
            hot.extend(range(a, b))
        elif p.section in ("intro", "groove", "break", "outro"):
            rest.extend(range(a, b))
    if not hot:
        return None
    drop_loud = sum(heights[i] for i in hot) / len(hot) / 31.0
    rest_loud = (sum(heights[i] for i in rest) / len(rest) / 31.0) if rest else drop_loud
    punch = sum(abs(heights[i] - heights[i - 1]) for i in hot if i > 0) / len(hot) / 31.0
    bright = sum(white[i] for i in hot) / len(hot) / 7.0
    return WaveStats(drop_loud, rest_loud, punch, bright)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def score(mood: str = "", bpm: float = 0.0, genre: str = "", wave: Optional[WaveStats] = None) -> Intensity:
    why: List[str] = []
    s = _MOOD_BASE.get(mood, 0.5)
    if mood:
        why.append(f"rekordbox mood {mood}")
    if bpm > 0:
        if bpm < 95:
            adj = -0.1
        elif bpm < 115:
            adj = -0.05
        elif bpm < 124:
            adj = 0.0
        elif bpm < 135:
            adj = 0.05
        else:
            adj = 0.1
        s += adj
        why.append(f"{bpm:.0f} BPM")
    g = genre.lower()
    if g:
        if any(w in g for w in _HARD_GENRES):
            s += 0.12
            why.append(f"genre {genre}")
        elif any(w in g for w in _SOFT_GENRES):
            s -= 0.12
            why.append(f"genre {genre}")
    if wave is not None:
        lift = wave.drop_loud - wave.rest_loud
        s += _clamp((lift - 0.08) * 1.2, -0.1, 0.15)
        s += _clamp((wave.drop_loud - 0.6) * 0.4, -0.04, 0.08)
        s += _clamp((wave.punch - 0.12) * 1.0, -0.03, 0.1)
        s += _clamp((wave.bright - 0.4) * 0.3, -0.03, 0.08)
        why.append(f"drops {100 * lift:+.0f}% level vs the rest")
        if wave.punch >= 0.16:
            why.append("punchy drops")
        if wave.bright >= 0.55:
            why.append("bright, busy drops")
    return Intensity(round(_clamp(s, 0.0, 1.0), 2), why)


def for_track(mood: str, bpm: float, genre: str, wave: Optional[bytes], phrases: Sequence,
              rate: float = WAVE_RATE) -> Intensity:
    stats = wave_stats(wave, phrases, bpm, rate) if wave else None
    return score(mood, bpm, genre, stats)


def describe(i: Optional[Intensity]) -> Optional[Dict]:
    if i is None:
        return None
    return {"score": i.score, "label": i.label, "why": i.why}


def rate_intensity(info, phrases: Sequence, wave: Optional[bytes] = None) -> Intensity:
    """Score a TrackInfo in place (sets ``intensity`` and ``intensity_why``)."""
    i = for_track(info.mood, info.bpm, info.genre, wave, phrases)
    if wave and not any("level" in w for w in i.why):
        i.why.append("no drops to compare in the waveform")
    info.intensity, info.intensity_why = i.score, list(i.why)
    return i
