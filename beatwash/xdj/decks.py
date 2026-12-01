# SPDX-License-Identifier: GPL-3.0-or-later
"""Deck state shared by the real XDJ link and the XDJ simulator, and the logic that
decides which deck the lights follow."""

from __future__ import annotations

from dataclasses import dataclass, field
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


class DeckFollower:
    """Pick the deck to follow: on air and playing; during a mix, stay on the outgoing deck
    until it stops or leaves the air, so the lights don't flip between two tracks."""

    def __init__(self) -> None:
        self.current: Optional[int] = None

    def pick(self, decks: Dict[int, Deck]) -> Optional[Deck]:
        live = [d for d in decks.values() if d.playing and (d.on_air or not any(x.on_air for x in decks.values()))]
        cur = decks.get(self.current) if self.current is not None else None
        if cur and cur in live:
            return cur
        if not live:
            return cur if cur else None
        live.sort(key=lambda d: (not d.master, d.player))
        self.current = live[0].player
        return live[0]


def deck_to_music(deck: Optional[Deck], source: str = "xdj") -> MusicState:
    if deck is None:
        return MusicState(source=source)
    m = MusicState(source=source, playing=deck.playing, bpm=round(deck.bpm, 1), beat=deck.beat,
                   confidence=1.0, track=deck.track, phrases=deck.phrases, energy=0.8 if deck.playing else 0.0)
    m.track.deck = str(deck.player)
    place_in_phrases(m)
    if not deck.phrases:
        m.section = "groove"
    # Without audio we still want a beat pulse: model a kick on every beat.
    m.kick = max(0.0, 1.0 - m.phase * 4) if deck.playing else 0.0
    level = {"intro": .45, "groove": .7, "build": .55 + .4 * m.section_progress, "drop": 1.0,
             "break": .3, "outro": .4}.get(m.section, .7)
    m.energy = level if deck.playing else 0.0
    return m
