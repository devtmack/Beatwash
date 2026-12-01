# SPDX-License-Identifier: GPL-3.0-or-later
"""A pretend Pro DJ Link rig: an XDJ-XZ (two decks), or two to four CDJs on a DJM, real
rekordbox-style phrase data, and a DJ who mixes.

It writes masked PSSI analysis files like an exported USB stick and reads them back
through the same parser as the real link, and uses the same deck-following logic.
So the phrase reading, the deck handover during mixes and the link-drop fallback all
get exercised without the hardware. Tests can add the awkward parts of a real night: a
track previewed in headphones on a spare deck, the tempo master handed to the new track,
fader start (no mixer on the link, decks stop when their fader comes down), a player
rebooting mid-set and short link blips.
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
from .decks import LINK_GRACE, Deck, DeckFollower, coast, deck_to_music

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
    """``players`` decks (2 = an XDJ-XZ). Each track plays for most of its length, the next one
    starts on the next deck 16 bars before the end and the faders swap 8 bars later.

    ``mixer``: a DJM (or the XZ's own mixer) reports on-air flags; without one, ``fader_start``
    makes the outgoing deck stop when its fader comes down. ``preview``: the deck after the
    next one plays a track in headphones (fader down) through every mix. ``master_late``: the
    DJ hands the tempo master to the new track 2 bars after its fader comes up, not at once.
    ``reboot``: (player, at, seconds) that player drops off the link. ``blips``: (at, seconds)
    gaps where the whole link goes quiet."""

    name = "xdj"
    MODELS = {2: "XDJ-XZ", 3: "CDJ-2000NXS2", 4: "CDJ-3000"}

    def __init__(self, folder: Path, t0: Optional[float] = None, drop_link_every: float = 0.0,
                 seed: int = 1, players: int = 2, mixer: bool = True, fader_start: bool = False,
                 preview: bool = False, master_late: bool = False,
                 reboot: Optional[Tuple[int, float, float]] = None,
                 blips: Tuple[Tuple[float, float], ...] = ()) -> None:
        self.t0 = time.monotonic() if t0 is None else t0
        self.rng = random.Random(seed)
        self.tracks = []
        for i, (title, artist, key, bpm, mood, layout, genre, lift) in enumerate(TRACKS):
            ext = write_track(folder / f"sim-{i}", mood, layout, bpm, lift)
            s = read_structure(ext)
            assert s is not None                  # we just wrote this file with its phrases
            phrases = to_phrases(s)
            length = phrases[-1].start_beat + phrases[-1].beats
            info = TrackInfo(title, artist, key, mood=s.mood, genre=genre, bpm=bpm, track_id=str(i + 1))
            rate_intensity(info, phrases, read_waveform(ext))
            self.tracks.append((info, bpm, phrases, length))
        self.follower = DeckFollower()
        self.drop_link_every = drop_link_every
        self.players = max(2, min(4, players))
        self.model = self.MODELS[self.players]
        self.mixer, self.fader_start, self.preview, self.master_late = mixer, fader_start, preview, master_late
        self.reboot, self.blips = reboot, blips
        self.status = f"Simulated {self.model}"
        self.connected = True
        self._last: Optional[Tuple[Deck, float]] = None
        self._schedule = self._plan()

    def _plan(self):
        """[(start_time, track index, deck)] for a long set, back to back with overlaps."""
        plan, t = [], 0.0
        for k in range(200):
            idx = k % len(self.tracks)
            info, bpm, phrases, length = self.tracks[idx]
            plan.append((t, idx, k % self.players + 1))
            t += (length - 64) * 60.0 / bpm      # next track starts 16 bars before this ends
        return plan

    def _deck(self, deck_n: int, idx: int, beat: float, **flags) -> Deck:
        info, bpm, phrases, length = self.tracks[idx]
        return Deck(player=deck_n, bpm=bpm, beat=beat, beat_in_bar=int(beat) % 4,
                    track=TrackInfo(**{**vars(info), "intensity_why": list(info.intensity_why)}),
                    phrases=phrases, track_key=(deck_n, "usb", idx), model=self.model, **flags)

    def decks(self, now: float) -> Dict[int, Deck]:
        el = now - self.t0
        out: Dict[int, Deck] = {}
        for i, (start, idx, deck_n) in enumerate(self._schedule):
            info, bpm, phrases, length = self.tracks[idx]
            beat = (el - start) * bpm / 60.0
            if beat < 0 or beat >= length:
                continue
            nxt_start = self._schedule[i + 1][0] if i + 1 < len(self._schedule) else 1e18
            nxt_bpm = self.tracks[self._schedule[i + 1][1]][1] if i + 1 < len(self._schedule) else bpm
            # incoming deck's fader comes up 8 bars after it starts; outgoing drops then too
            fader_up = not (beat < 32 and i > 0) and (el < nxt_start + 32 * 60.0 / nxt_bpm)
            if self.fader_start and not fader_up and beat >= 32:
                continue                         # fader down: the player stops on its cue
            if self.master_late:
                master = (beat >= 40 or i == 0) and el < nxt_start + 40 * 60.0 / nxt_bpm
            else:
                master = fader_up
            out[deck_n] = self._deck(deck_n, idx, beat, playing=True, on_air=fader_up and self.mixer,
                                     master=master)
        if self.preview and self.players >= 3:
            # the DJ checks a track in headphones on a spare deck, fader down
            spare = next((n for n in range(self.players, 0, -1) if n not in out), None)
            if spare is not None:
                out[spare] = self._deck(spare, 3, (el * 0.4) % 64, playing=True, on_air=False)
        if self.reboot and self.reboot[1] <= el < self.reboot[1] + self.reboot[2]:
            out.pop(self.reboot[0], None)
        return out

    def state(self, now: Optional[float] = None) -> MusicState:
        now = time.monotonic() if now is None else now
        if self.drop_link_every and (now - self.t0) % self.drop_link_every > self.drop_link_every - 20:
            self.connected = False
            self.status = "Simulated link drop"
            return MusicState(source="xdj")
        el = now - self.t0
        if any(at <= el < at + secs for at, secs in self.blips):
            self.connected = False
            self.status = "Simulated link blip"
            if self._last and now - self._last[1] < LINK_GRACE:
                return deck_to_music(coast(self._last[0], now - self._last[1]))
            return MusicState(source="xdj")
        self.connected = True
        self.status = f"Simulated {self.model}"
        deck = self.follower.pick(self.decks(now), now)
        self._last = (deck, now) if deck is not None else None
        return deck_to_music(deck)

    def describe(self) -> dict:
        return {"name": self.name, "status": self.status, "connected": self.connected, "simulated": True}
