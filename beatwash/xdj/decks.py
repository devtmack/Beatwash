# SPDX-License-Identifier: GPL-3.0-or-later
"""Deck state shared by the real XDJ link and the XDJ simulator, and the logic that
decides which deck the lights follow."""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional

from ..engine.music import MusicState, Phrase, TrackInfo, place_in_phrases


@dataclass
class Deck:
    player: int
    playing: bool = False
    on_air: bool = False
    master: bool = False
    bpm: float = 0.0             # tempo as playing (track BPM x pitch)
    beat: float = 0.0            # 0-based beat in the track, fractional
    beat_in_bar: int = 0         # 0..3, from the player
    track: TrackInfo = field(default_factory=TrackInfo)
    phrases: List[Phrase] = field(default_factory=list)
    track_key: Optional[tuple] = None
    model: str = ""              # "CDJ-3000", "XDJ-XZ", ... ("" = unknown)


ON_AIR_GRACE = 1.0       # seconds a still-playing deck may lose its on-air flag before we leave it
MASTER_HANDOVER = 4.0    # seconds the tempo master must sit on another live deck before we follow it
LINK_GRACE = 3.0         # seconds the lights coast on the last deck when the whole link goes quiet


class DeckFollower:
    """Pick the deck to follow, with 2 to 6 players and any mixer.

    A deck is live when it is playing and on air. The on-air flags come from a DJM (or the
    XDJ-XZ's own mixer) over the link; with no mixer on the link every playing deck counts.
    During a mix the lights stay on the outgoing deck until it stops (fader start returns it
    to its cue), leaves the air, or the DJ hands it the tempo master and leaves it there, so
    the show doesn't flip between two tracks. A deck that vanishes (a player rebooting) is
    left at once; a flickering on-air flag on a deck that is still playing is ridden out."""

    def __init__(self) -> None:
        self.current: Optional[int] = None
        self._off_air_since: Optional[float] = None
        self._master_since: Optional[float] = None

    def _take(self, deck: Deck) -> Deck:
        self.current = deck.player
        self._off_air_since = self._master_since = None
        return deck

    def pick(self, decks: Dict[int, Deck], now: Optional[float] = None) -> Optional[Deck]:
        now = time.monotonic() if now is None else now
        any_air = any(d.on_air for d in decks.values())
        live = [d for d in decks.values() if d.playing and (d.on_air or not any_air)]
        cur = decks.get(self.current) if self.current is not None else None
        if cur is not None and any(d.player == cur.player for d in live):
            self._off_air_since = None
            other = next((d for d in live if d.master and d.player != cur.player), None)
            if other is None or cur.master:
                self._master_since = None
                return cur
            if self._master_since is None:
                self._master_since = now
            return self._take(other) if now - self._master_since >= MASTER_HANDOVER else cur
        if cur is not None and cur.playing and live:
            # Still playing but off the air: ride out a flicker before handing over.
            if self._off_air_since is None:
                self._off_air_since = now
            if now - self._off_air_since < ON_AIR_GRACE:
                return cur
        if not live:
            return cur
        live.sort(key=lambda d: (not d.master, d.player))
        return self._take(live[0])


def coast(deck: Deck, seconds: float) -> Deck:
    """The deck ``seconds`` later, assuming it kept playing: for riding out a short link drop."""
    if not deck.playing or deck.bpm <= 0:
        return deck
    return replace(deck, beat=deck.beat + seconds * deck.bpm / 60.0)


def deck_to_music(deck: Optional[Deck], source: str = "xdj") -> MusicState:
    if deck is None:
        return MusicState(source=source)
    m = MusicState(source=source, playing=deck.playing, bpm=round(deck.bpm, 1), beat=deck.beat,
                   confidence=1.0, track=deck.track, phrases=deck.phrases, energy=0.8 if deck.playing else 0.0)
    m.track = replace(deck.track, deck=str(deck.player))
    place_in_phrases(m)
    if not deck.phrases:
        m.section = "groove"
    # Without audio we still want a beat pulse: model a kick on every beat.
    m.kick = max(0.0, 1.0 - m.phase * 4) if deck.playing else 0.0
    level = {"intro": .45, "groove": .7, "build": .55 + .4 * m.section_progress, "drop": 1.0,
             "break": .3, "outro": .4}.get(m.section, .7)
    m.energy = level if deck.playing else 0.0
    return m
