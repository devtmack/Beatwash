# SPDX-License-Identifier: GPL-3.0-or-later
"""Record a set's music data and the engine's choices, and play it back as a music source.

A recording is a small JSON-lines file in ``<data dir>/recordings/``. It holds what the
engine heard (source, deck, BPM, beat, section, energy and kick, sampled once a beat and
on every change), the track's text and phrases when the track changes, and every scene
the engine picked. It never holds audio or file paths: titles that look like a path are
cut to their last part.

Lines (``at`` is seconds since the recording started):

    {"t": "hello", "v": 1, "started": "2026-12-01T21:04:00"}
    {"t": "track", "at": 0.0, "track": {...TrackInfo...}, "phrases": [[section, start, beats, fill], ...]}
    {"t": "m", "at": 0.48, "src": "xdj", "playing": true, "bpm": 126.0, "beat": 33.0, ...}
    {"t": "scene", "at": 0.48, "section": "drop", "layers": ["cycle", "odd_even"], ...}

``RecordingMusic`` replays one in real time and loops it, so "Music from: Recording" can
run the same set again in Preview only or on the lights.
"""

from __future__ import annotations

import bisect
import json
import logging
import math
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, TextIO

from .music import SECTIONS, MusicSource, MusicState, Phrase, TrackInfo, place_in_phrases

log = logging.getLogger(__name__)
VERSION = 1
HEARTBEAT_S = 2.0           # a line at least this often while nothing plays
NAME_RE = re.compile(r"^[\w.-]+\.jsonl$")


def safe_text(s: str) -> str:
    """Track text without any path: ``C:\\Music\\x\\Song.mp3`` -> ``Song.mp3``."""
    s = str(s or "")
    return re.split(r"[\\/]", s)[-1][:200]


def track_dict(t: TrackInfo) -> dict:
    return {"title": safe_text(t.title), "artist": safe_text(t.artist), "key": t.key[:8], "deck": str(t.deck)[:8],
            "mood": t.mood, "genre": safe_text(t.genre), "bpm": round(t.bpm, 3),
            "intensity": None if t.intensity is None else round(t.intensity, 4), "track_id": str(t.track_id)[:32]}


class ShowRecorder:
    """Writes one recording while it is on. ``tick`` is called from the engine's frame."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.file: Optional[Path] = None
        self._fh: Optional[TextIO] = None
        self._t0 = 0.0
        self._last_beat: Optional[int] = None
        self._last_key: tuple = ()
        self._last_track: tuple = ()
        self._last_scene = None
        self._last_line = 0.0
        self._lock = threading.Lock()

    @property
    def on(self) -> bool:
        return self._fh is not None

    def start(self, now: float) -> str:
        with self._lock:
            if self._fh is not None:
                return self.file.name if self.file else ""
            self.folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
            path = self.folder / f"set-{stamp}.jsonl"
            n = 2
            while path.exists():
                path = self.folder / f"set-{stamp}-{n}.jsonl"
                n += 1
            self.file = path
            self._fh = path.open("w", encoding="utf-8")
            self._t0 = now
            self._last_beat, self._last_key, self._last_track, self._last_scene = None, (), (), None
            self._write({"t": "hello", "v": VERSION, "started": datetime.now().isoformat(timespec="seconds")})
            return path.name

    def stop(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                finally:
                    self._fh = None

    def _write(self, d: dict) -> None:
        if self._fh is None:
            return
        self._fh.write(json.dumps(d, separators=(",", ":")) + "\n")

    def tick(self, now: float, m: MusicState, source: str, scene) -> None:
        with self._lock:
            if self._fh is None:
                return
            at = round(now - self._t0, 3)
            t = m.track
            tkey = (t.title, t.artist, t.deck, t.track_id, len(m.phrases), m.phrases[0].start_beat if m.phrases else 0)
            if tkey != self._last_track:
                self._last_track = tkey
                self._write({"t": "track", "at": at, "track": track_dict(t),
                             "phrases": [[p.section, p.start_beat, p.beats, p.fill_start] for p in m.phrases]})
            beat = int(math.floor(m.beat)) if m.playing else None
            key = (source, m.playing, m.section, round(m.section_start, 2), m.in_fill)
            due = (beat != self._last_beat or key != self._last_key or now - self._last_line >= HEARTBEAT_S)
            if due:
                self._last_beat, self._last_key, self._last_line = beat, key, now
                self._write({"t": "m", "at": at, "src": source, "deck": str(t.deck)[:8], "playing": m.playing,
                             "bpm": round(m.bpm, 3), "beat": round(m.beat, 4), "bpb": m.beats_per_bar,
                             "energy": round(m.energy, 3), "kick": round(m.kick, 3), "section": m.section,
                             "section_start": round(m.section_start, 3), "section_beats": round(m.section_beats, 3),
                             "conf": round(m.confidence, 3), "fill": m.in_fill, "live_audio": m.live_audio})
            if scene is not None and scene is not self._last_scene:
                self._last_scene = scene
                self._write({"t": "scene", "at": at, "section": scene.section,
                             "layers": [ly.effect for ly in scene.layers], "name": safe_text(scene.name),
                             "intensity": round(scene.intensity, 4), "transition": scene.transition})
            self._fh.flush()

    def describe(self) -> dict:
        return {"on": self.on, "file": self.file.name if self.on and self.file else ""}


def list_recordings(folder: Path) -> List[dict]:
    folder = Path(folder)
    out = []
    if folder.is_dir():
        for p in sorted(folder.glob("*.jsonl"), reverse=True):
            out.append({"name": p.name, "size": p.stat().st_size})
    return out


def load(path: Path) -> dict:
    """Read a recording into music samples, tracks and scenes. Bad lines are skipped."""
    samples, tracks, scenes = [], [], []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind = d.get("t")
        if kind == "m":
            samples.append(d)
        elif kind == "track":
            tracks.append(d)
        elif kind == "scene":
            scenes.append(d)
    return {"samples": samples, "tracks": tracks, "scenes": scenes,
            "seconds": max([d["at"] for d in samples + tracks + scenes] or [0.0])}


class RecordingMusic(MusicSource):
    """Plays a recording back as the music, in real time, looping at the end."""

    name = "recording"

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.file = ""
        self._rec: Optional[dict] = None
        self._at: List[float] = []
        self._track_at: List[float] = []
        self._t0: Optional[float] = None
        self._looked = -1e9

    def open(self, name: str = "") -> str:
        """Load ``name`` (default: the newest recording) and play it from the start."""
        if name and not NAME_RE.match(name):
            raise ValueError("Unknown recording")
        if not name:
            found = list_recordings(self.folder)
            if not found:
                raise ValueError("No recordings yet. Turn on Record this set first.")
            name = found[0]["name"]
        path = self.folder / name
        if not path.is_file():
            raise ValueError("Unknown recording")
        self.load_data(load(path))
        self.file = name
        return name

    def load_data(self, rec: dict) -> None:
        self._rec = rec
        self._at = [d["at"] for d in rec["samples"]]
        self._track_at = [d["at"] for d in rec["tracks"]]
        self._t0 = None

    def restart(self) -> None:
        self._t0 = None

    def state(self, now: Optional[float] = None) -> MusicState:
        now = time.monotonic() if now is None else now
        rec = self._rec
        if rec is None and now - self._looked >= 2.0:     # picked before any file: try the newest
            self._looked = now
            try:
                self.open()
            except (ValueError, OSError):
                return MusicState(source="recording")
            rec = self._rec
        if rec is None or not self._at:
            return MusicState(source="recording")
        if self._t0 is None:
            self._t0 = now - self._at[0]
        length = max(rec["seconds"], self._at[-1]) + 0.5
        pos = (now - self._t0) % length
        i = max(0, bisect.bisect_right(self._at, pos) - 1)
        d = rec["samples"][i]
        m = MusicState(source="recording", playing=bool(d.get("playing")), bpm=float(d.get("bpm", 0)),
                       beats_per_bar=int(d.get("bpb", 4)) or 4, energy=float(d.get("energy", 0)),
                       confidence=float(d.get("conf", 0)), live_audio=bool(d.get("live_audio")))
        ahead = max(0.0, pos - d["at"])
        m.beat = float(d.get("beat", 0)) + (ahead * m.bpm / 60.0 if m.playing else 0.0)
        if i + 1 < len(self._at) and rec["samples"][i + 1].get("playing"):
            nxt = float(rec["samples"][i + 1]["beat"])
            if nxt >= float(d.get("beat", 0)):
                m.beat = min(m.beat, nxt)       # never run past the next sample
        section = d.get("section", "groove")
        m.section = section if section in SECTIONS else "groove"
        m.section_start = float(d.get("section_start", 0))
        m.section_beats = float(d.get("section_beats", 0))
        m.in_fill = bool(d.get("fill"))
        m.kick = float(d.get("kick", 0)) * math.exp(-m.phase * 6)
        j = bisect.bisect_right(self._track_at, pos) - 1
        if j >= 0:
            tr = rec["tracks"][j]
            info = {k: v for k, v in tr.get("track", {}).items() if k in TrackInfo.__dataclass_fields__}
            m.track = TrackInfo(**info)
            m.phrases = [Phrase(str(p[0]), float(p[1]), float(p[2]), None if p[3] is None else float(p[3]))
                         for p in tr.get("phrases", []) if len(p) == 4]
            if m.phrases:
                place_in_phrases(m)
        return m

    def describe(self) -> dict:
        rec = self._rec
        return {"name": self.name, "file": self.file,
                "status": f"Replaying {self.file}" if self.file else "No recording loaded",
                "seconds": round(rec["seconds"], 1) if rec else 0.0}
