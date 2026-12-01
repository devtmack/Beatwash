# SPDX-License-Identifier: GPL-3.0-or-later
"""Manual cue mode: cues, playbacks (cue stacks) and the auto/manual blend per group.

Beatwash builds the show itself. Manual mode is for gigs where someone is at the desk:

- A **cue** is a snapshot of the look (every fixture, or only some groups) with a name,
  a colour tag, a fade time and a delay. It stores intensity, colour, white, amber, UV,
  strobe speed and pan/tilt per fixture. It never stores fog, laser state or arming, and
  fog machines and lasers are never part of a cue.
- A **playback** is an ordered list of cues with GO, BACK, pause and release, and its own
  fader. Up to ``PLAYBACKS`` run at once. Intensity merges HTP (highest wins) or LTP
  (the latest playback wins), set per playback; colour and position always come from the
  brightest (HTP) or the latest (LTP) playback.
- Each fixture **group** is Auto (the engine only), Manual (the playbacks only; dark when
  nothing is up) or Blend (a playback takes over in proportion to its fader and hands back
  to the engine as the fader comes down). Groups are Blend unless set otherwise.

A **timeline** (per track) places playback actions on the track's beat grid, against its
rekordbox phrases. As the deck the lights follow plays over Pro DJ Link, each entry fires
when the playhead crosses its beat: GO, BACK or release a playback, or go to one cue.
Timelines are saved per rekordbox track id, checked against the title, and found again
by title and artist when the id differs (another USB stick or a re-export). Seeking or
loading a track never fires anything; only playing forward through a beat does, and
nothing fires while Kill is on.

The merge runs inside the live engine's frame (``LiveEngine.states``), before the
engine's flash, strobe button, group levels, fog, lasers and blackout, so all of those
and every safety limit still apply to cue output. Kill sits above everything in ``Show``.
Playback state (what's running, fader positions) is momentary and never saved.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast

from .render import LightState
from .safety import MANUAL_MAX_S, MAX_FLASH_HZ

log = logging.getLogger(__name__)

FORMAT = "beatwash-cues"
VERSION = 1
PLAYBACKS = 8
MAX_CUES = 200
MAX_FADE_S = 60.0
MAX_DELAY_S = 60.0
TAGS = ("pink", "red", "orange", "yellow", "green", "aqua", "blue", "purple")   # the hot cue colours
MODES = ("auto", "manual", "blend")
DEFAULT_MODE = "blend"
MERGES = ("htp", "ltp")
TIMELINE_ACTIONS = ("go", "back", "goto", "release")
MAX_TIMELINES = 500
MAX_ENTRIES = 64           # per track
MAX_BEAT = 20000           # about 2.5 hours at 130 BPM
JUMP_BEATS = 8.0           # a bigger jump forward is a seek, not playing through
_LEVELS = ("intensity", "white", "amber", "uv", "pan", "tilt")
_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def _f(v, lo: float, hi: float, default: float) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:          # NaN
        return default
    return max(lo, min(hi, v))


def clean_state(d) -> Optional[dict]:
    """One fixture's stored values, checked. Anything else (fog, lasers, arming, unknown
    keys from a newer Beatwash) is dropped."""
    if not isinstance(d, dict):
        return None
    out: Dict[str, Any] = {k: round(_f(d.get(k, 0.5 if k in ("pan", "tilt") else 0.0), 0.0, 1.0, 0.0), 4) for k in _LEVELS}
    col = d.get("color")
    if not isinstance(col, (list, tuple)) or len(col) != 3:
        col = (1.0, 1.0, 1.0)
    out["color"] = [round(_f(c, 0.0, 1.0, 1.0), 4) for c in col]
    out["strobe_hz"] = round(_f(d.get("strobe_hz", 0.0), 0.0, MAX_FLASH_HZ, 0.0), 3)
    return out


def state_dict(st: LightState) -> dict:
    return cast(dict, clean_state({"intensity": st.intensity, "color": list(st.color), "white": st.white,
                        "amber": st.amber, "uv": st.uv, "strobe_hz": st.strobe_hz,
                        "pan": st.pan, "tilt": st.tilt}))


def to_light(d: dict) -> LightState:
    return LightState(intensity=d["intensity"], color=tuple(d["color"]), white=d["white"],
                      amber=d["amber"], uv=d["uv"], strobe_hz=min(MAX_FLASH_HZ, d["strobe_hz"]),
                      pan=d["pan"], tilt=d["tilt"])


def lerp(a: LightState, b: LightState, k: float) -> LightState:
    """A crossfade from ``a`` to ``b``. Strobe speed snaps at the half-way point."""
    if k <= 0:
        return a.copy()
    if k >= 1:
        return b.copy()
    m = lambda x, y: x + (y - x) * k  # noqa: E731
    return LightState(intensity=m(a.intensity, b.intensity),
                      color=tuple(m(x, y) for x, y in zip(a.color, b.color)),
                      white=m(a.white, b.white), amber=m(a.amber, b.amber), uv=m(a.uv, b.uv),
                      strobe_hz=b.strobe_hz if k >= 0.5 else a.strobe_hz,
                      pan=m(a.pan, b.pan), tilt=m(a.tilt, b.tilt))


@dataclass
class Cue:
    id: str
    name: str
    tag: str = "blue"
    fade: float = 1.0
    delay: float = 0.0
    states: Dict[str, dict] = field(default_factory=dict)    # fixture id -> clean_state()

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "tag": self.tag, "fade": self.fade,
                "delay": self.delay, "states": {k: dict(v) for k, v in self.states.items()}}

    def summary(self) -> dict:
        return {"id": self.id, "name": self.name, "tag": self.tag, "fade": self.fade,
                "delay": self.delay, "fixtures": sorted(self.states)}


def _name(v, what: str) -> str:
    v = " ".join(str(v or "").split())[:40]
    if not v:
        raise ValueError(f"Give the {what} a name")
    return v


def clean_cue(d) -> Cue:
    if not isinstance(d, dict):
        raise ValueError("Bad cue")
    cid = str(d.get("id", ""))
    if not _ID.fullmatch(cid) or len(cid) > 48:
        raise ValueError(f"Bad cue id {cid!r}")
    states = {}
    for fid, st in (d.get("states") or {}).items() if isinstance(d.get("states"), dict) else ():
        st = clean_state(st)
        if st is not None:
            states[str(fid)[:80]] = st
    tag = str(d.get("tag")) if d.get("tag") in TAGS else "blue"
    return Cue(cid, _name(d.get("name"), "cue"), tag, round(_f(d.get("fade", 1.0), 0.0, MAX_FADE_S, 1.0), 2),
               round(_f(d.get("delay", 0.0), 0.0, MAX_DELAY_S, 0.0), 2), states)


def _text(v, n: int = 120) -> str:
    return " ".join(str(v or "").split())[:n]


def track_key(track) -> str:
    """Where a track's timeline is filed: its rekordbox id, or its title and artist."""
    tid = _text(getattr(track, "track_id", ""), 60)
    if tid:
        return "id:" + tid
    title = _text(getattr(track, "title", ""))
    if not title:
        return ""
    return ("t:" + title + "|" + _text(getattr(track, "artist", ""))).casefold()


def clean_entry(d, cues: Optional[Dict[str, "Cue"]] = None) -> dict:
    """One timeline entry: at ``beat`` (0-based, on the track's beat grid), do ``do`` on
    playback ``pb``; ``goto`` also names a cue."""
    if not isinstance(d, dict):
        raise ValueError("Bad timeline entry")
    beat = _f(d.get("beat"), -1.0, MAX_BEAT, -1.0)
    if beat < 0:
        raise ValueError("Pick a beat in the track")
    try:
        pb = int(d["pb"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("Pick a playback") from None
    if not 1 <= pb <= PLAYBACKS:
        raise ValueError("Pick a playback")
    do = d.get("do")
    if do not in TIMELINE_ACTIONS:
        raise ValueError("Pick what the timeline does")
    e = {"beat": int(round(beat)), "pb": pb, "do": do}
    if do == "goto":
        cue = str(d.get("cue") or "")
        if not cue or (cues is not None and cue not in cues):
            raise ValueError("Pick a cue to go to")
        e["cue"] = cue
    return e


def clean_timelines(data, cues: Dict[str, "Cue"]) -> Dict[str, dict]:
    raw: dict = data["timelines"] if isinstance(data, dict) and isinstance(data.get("timelines"), dict) else {}
    out: Dict[str, dict] = {}
    for k, t in list(raw.items())[:MAX_TIMELINES]:
        key = str(k)[:200]
        if not key or not isinstance(t, dict):
            continue
        entries = []
        for d in (t.get("entries") or [])[:MAX_ENTRIES] if isinstance(t.get("entries"), list) else ():
            try:
                e = clean_entry(d, cues)
            except ValueError:
                continue
            if e not in entries:
                entries.append(e)
        entries.sort(key=lambda e: (e["beat"], e["pb"]))
        out[key] = {"title": _text(t.get("title")), "artist": _text(t.get("artist")), "entries": entries}
    return out


@dataclass
class Playback:
    """One cue stack on one fader. ``name``, ``cues`` and ``merge`` are saved; the rest is
    what it's doing right now and is never saved."""
    number: int
    name: str = ""
    cues: List[str] = field(default_factory=list)
    merge: str = "htp"
    # momentary
    fader: float = 1.0
    index: int = -1                  # position in ``cues``; -1 = idle
    cue: Optional[str] = None        # cue showing (may be a recalled cue outside the list)
    t0: float = 0.0                  # when the current transition started
    fade: float = 0.0
    delay: float = 0.0
    held: float = 0.0                # seconds spent paused during this transition
    paused_at: Optional[float] = None
    start: Dict[str, Tuple[LightState, float]] = field(default_factory=dict)   # what it showed at GO
    release_t0: Optional[float] = None
    release_fade: float = 0.0
    order: int = 0                   # when it was last triggered, for LTP

    @property
    def active(self) -> bool:
        return self.cue is not None

    def config(self) -> dict:
        return {"number": self.number, "name": self.name, "cues": list(self.cues), "merge": self.merge}

    def progress(self, now: float) -> float:
        t = (self.paused_at if self.paused_at is not None else now) - self.t0 - self.held - self.delay
        if t < 0:
            return 0.0
        return 1.0 if self.fade <= 0 else min(1.0, t / self.fade)


class CueFrame:
    """The playbacks' merged output for one frame, ready to lay over the engine's."""

    def __init__(self, owner: "CueEngine", fixtures: Dict[str, Tuple[LightState, float, float, str]],
                 strobing: bool) -> None:
        self.owner = owner
        self.fixtures = fixtures         # fid -> (state, level, weight, mode)
        self.strobing = strobing         # a cue strobes this frame (counts toward the strobe budget)

    def apply(self, out: Dict[str, LightState], strobe_allowed: bool, now: float) -> None:
        strobe_ok = self.strobing and strobe_allowed
        for fid, (st, level, w, mode) in self.fixtures.items():
            auto = out.get(fid)
            if auto is None:
                continue
            if mode == "manual":
                new = st.copy()
                new.intensity = min(1.0, level)
            else:            # blend
                if w <= 0:
                    continue
                new = lerp(auto, st, w)
                new.intensity = min(1.0, auto.intensity * (1.0 - w) + level)
            if not strobe_ok:
                new.strobe_hz = 0.0
            new.strobe_hz = min(MAX_FLASH_HZ, new.strobe_hz)
            out[fid] = new


class CueEngine:
    def __init__(self, path: Optional[Path] = None, clock=time.monotonic) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.cues: Dict[str, Cue] = {}
        self.playbacks: List[Playback] = [Playback(n) for n in range(1, PLAYBACKS + 1)]
        self.modes: Dict[str, str] = {}
        self._order = 0
        self._strobe_since = 0.0
        self._strobe_key: frozenset = frozenset()
        self._strobe_blocked: frozenset = frozenset()
        self._strobe_key_now: frozenset = frozenset()
        self.timelines: Dict[str, dict] = {}
        self.timeline_on = True
        self.fired: List[dict] = []          # the last few timeline entries that fired
        self._music = None                   # the music state the timeline last saw
        self._tl_pos: Optional[Tuple[str, float]] = None
        self._lock = threading.RLock()
        if self.path and self.path.exists():
            try:
                self.load_dict(json.loads(self.path.read_text(encoding="utf-8")), save=False)
            except Exception as e:
                log.warning("Couldn't read cues: %s", e)

    # ------------------------------------------------------------------ files
    def to_dict(self) -> dict:
        with self._lock:
            return {"format": FORMAT, "version": VERSION,
                    "cues": [c.to_dict() for c in self.cues.values()],
                    "playbacks": [p.config() for p in self.playbacks],
                    "modes": dict(self.modes),
                    "timeline_on": self.timeline_on,
                    "timelines": {k: {**t, "entries": [dict(e) for e in t["entries"]]}
                                  for k, t in self.timelines.items()}}

    def load_dict(self, data, save: bool = True) -> None:
        """Replace every cue, playback and group mode (a venue load). Everything running stops."""
        cues, pbs, modes = clean(data)
        with self._lock:
            self.cues = cues
            self.modes = modes
            self.timelines = clean_timelines(data, cues)
            self.timeline_on = bool(data.get("timeline_on", True))
            self._tl_pos = None
            for p, conf in zip(self.playbacks, pbs):
                self._stop(p)
                p.name, p.cues, p.merge, p.fader = conf["name"], conf["cues"], conf["merge"], 1.0
            if save:
                self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("Couldn't save cues: %s", e)

    # ------------------------------------------------------------------ cues
    def _free_id(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "cue"
        cid, n = base, 2
        while cid in self.cues:
            cid, n = f"{base}-{n}", n + 1
        return cid

    def record(self, show, engine, name: str, groups: Optional[Iterable[str]] = None,
               tag: str = "blue", fade: float = 1.0, delay: float = 0.0, cue_id: str = "") -> str:
        """Snapshot what the rig shows now into a new cue, or over ``cue_id``. With ``groups``,
        only fixtures in those groups. Fog machines and lasers are never recorded."""
        if show.killed:
            raise ValueError("Output is killed. Bring it back before recording a cue")
        groups = set(groups or ())
        keep = None
        if cue_id and not groups:          # re-record the fixtures the cue already has
            with self._lock:
                keep = set(self._cue(cue_id).states)
        seen = getattr(engine, "last_out", None) or show.states or {}
        states = {}
        for f in show.patch.fixtures:
            if groups and not groups.intersection(f.groups):
                continue
            if keep is not None and f.id not in keep:
                continue
            if _hazard(show, f):
                continue
            st = seen.get(f.id)
            states[f.id] = state_dict(st) if st is not None else cast(dict, clean_state({}))
        if not states:
            raise ValueError("No fixtures to record in those groups")
        with self._lock:
            if cue_id:
                cue = self._cue(cue_id)
                cue.states = states
            else:
                if len(self.cues) >= MAX_CUES:
                    raise ValueError(f"That's the limit of {MAX_CUES} cues. Delete some first")
                name = _name(name, "cue")
                cue = clean_cue({"id": self._free_id(name), "name": name, "tag": tag,
                                 "fade": fade, "delay": delay})
                cue.states = states
                self.cues[cue.id] = cue
            self._save()
            return cue.id

    def _cue(self, cid: str) -> Cue:
        try:
            return self.cues[cid]
        except KeyError:
            raise KeyError(cid) from None

    def edit(self, cid: str, data: dict) -> None:
        with self._lock:
            cue = self._cue(cid)
            if "name" in data:
                cue.name = _name(data["name"], "cue")
            if "tag" in data:
                if data["tag"] not in TAGS:
                    raise ValueError(f"Colour tag must be one of {', '.join(TAGS)}")
                cue.tag = data["tag"]
            if "fade" in data:
                cue.fade = round(_f(data["fade"], 0.0, MAX_FADE_S, cue.fade), 2)
            if "delay" in data:
                cue.delay = round(_f(data["delay"], 0.0, MAX_DELAY_S, cue.delay), 2)
            self._save()

    def delete(self, cid: str) -> None:
        with self._lock:
            self._cue(cid)
            del self.cues[cid]
            for p in self.playbacks:
                if p.cue == cid:
                    self._stop(p)
                p.cues = [c for c in p.cues if c != cid]
                if p.index >= len(p.cues):
                    p.index = len(p.cues) - 1
            for t in self.timelines.values():
                t["entries"] = [e for e in t["entries"] if e.get("cue") != cid]
            self._save()

    # ------------------------------------------------------------------ playbacks
    def pb(self, number) -> Playback:
        try:
            n = int(number)
        except (TypeError, ValueError):
            raise KeyError(number) from None
        if not 1 <= n <= PLAYBACKS:
            raise KeyError(number)
        return self.playbacks[n - 1]

    def configure(self, number, data: dict) -> None:
        with self._lock:
            p = self.pb(number)
            if "name" in data:
                p.name = " ".join(str(data["name"] or "").split())[:40]
            if "merge" in data:
                if data["merge"] not in MERGES:
                    raise ValueError("Merge must be HTP or LTP")
                p.merge = data["merge"]
            if "cues" in data:
                ids = [str(c) for c in (data["cues"] or [])]
                missing = [c for c in ids if c not in self.cues]
                if missing:
                    raise ValueError(f"No cue {missing[0]!r}")
                p.cues = ids[:MAX_CUES]
                if p.cue in p.cues:
                    p.index = p.cues.index(p.cue)
                elif p.index >= len(p.cues):
                    p.index = len(p.cues) - 1
            self._save()

    def set_mode(self, group: str, mode: str) -> None:
        if mode not in MODES:
            raise ValueError("Mode must be Auto, Manual or Blend")
        with self._lock:
            group = str(group)[:60]
            if mode == DEFAULT_MODE:
                self.modes.pop(group, None)
            else:
                self.modes[group] = mode
            self._save()

    def mode_of(self, groups: Iterable[str]) -> str:
        modes = {self.modes.get(g, DEFAULT_MODE) for g in groups} or {DEFAULT_MODE}
        for m in ("manual", "blend", "auto"):
            if m in modes:
                return m
        return DEFAULT_MODE

    def set_fader(self, number, value: float) -> None:
        with self._lock:
            self.pb(number).fader = _f(value, 0.0, 1.0, 0.0)

    def go(self, number, now: Optional[float] = None) -> None:
        """Next cue (wraps to the first). On a paused playback, GO carries on instead."""
        now = self.clock() if now is None else now
        with self._lock:
            p = self.pb(number)
            if p.paused_at is not None and p.active and p.release_t0 is None:
                self._resume(p, now)
                return
            if not p.cues:
                raise ValueError(f"Playback {p.number} has no cues")
            i = 0 if not p.active or p.index < 0 else (p.index + 1) % len(p.cues)
            self._fire(p, i, p.cues[i], now)

    def back(self, number, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        with self._lock:
            p = self.pb(number)
            if not p.cues:
                raise ValueError(f"Playback {p.number} has no cues")
            i = max(0, p.index - 1) if p.active else 0
            self._fire(p, i, p.cues[i], now)

    def goto(self, number, cid: str, now: Optional[float] = None) -> None:
        """Recall one cue on a playback. A cue that isn't in its list plays once; GO then
        carries on from where the list was."""
        now = self.clock() if now is None else now
        with self._lock:
            p = self.pb(number)
            self._cue(cid)
            i = p.cues.index(cid) if cid in p.cues else p.index
            self._fire(p, i, cid, now)

    def pause(self, number, now: Optional[float] = None) -> None:
        """Freeze the fade in progress; press again (or GO) to carry on."""
        now = self.clock() if now is None else now
        with self._lock:
            p = self.pb(number)
            if not p.active:
                return
            if p.paused_at is None:
                p.paused_at = now
            else:
                self._resume(p, now)

    def release(self, number, now: Optional[float] = None, fade: Optional[float] = None) -> None:
        """Hand the playback's fixtures back, fading out over the current cue's fade time."""
        now = self.clock() if now is None else now
        with self._lock:
            p = self.pb(number)
            if not p.active or p.release_t0 is not None:
                return
            cue = self.cues.get(p.cue or "")
            p.start = self._output(p, now)
            p.release_t0 = now
            p.release_fade = _f(fade if fade is not None else (cue.fade if cue else 0.0), 0.0, MAX_FADE_S, 0.0)
            p.paused_at = None
            if p.release_fade <= 0:
                self._stop(p)

    def release_all(self) -> None:
        with self._lock:
            for p in self.playbacks:
                self._stop(p)

    def _resume(self, p: Playback, now: float) -> None:
        if p.paused_at is not None:
            p.held += now - p.paused_at
            p.paused_at = None

    def _fire(self, p: Playback, index: int, cid: str, now: float) -> None:
        cue = self._cue(cid)
        p.start = self._output(p, now) if p.active else {}
        p.index, p.cue, p.t0 = index, cid, now
        p.fade, p.delay, p.held, p.paused_at = cue.fade, cue.delay, 0.0, None
        p.release_t0 = None
        self._order += 1
        p.order = self._order

    def _stop(self, p: Playback) -> None:
        p.index, p.cue, p.start, p.release_t0, p.paused_at = -1, None, {}, None, None

    def _output(self, p: Playback, now: float) -> Dict[str, Tuple[LightState, float]]:
        """What playback ``p`` shows now, per fixture: (state, presence 0..1), before its fader."""
        if not p.active:
            return {}
        if p.release_t0 is not None:
            t = now - p.release_t0
            k = 1.0 if p.release_fade <= 0 else min(1.0, max(0.0, t / p.release_fade))
            if k >= 1.0:
                self._stop(p)
                return {}
            return {fid: (st, pres * (1.0 - k)) for fid, (st, pres) in p.start.items()}
        cue = self.cues.get(p.cue or "")
        target = {fid: to_light(d) for fid, d in cue.states.items()} if cue else {}
        k = p.progress(now)
        out: Dict[str, Tuple[LightState, float]] = {}
        for fid in set(target) | set(p.start):
            a, b = p.start.get(fid), target.get(fid)
            if a and b:
                out[fid] = (lerp(a[0], b, k), a[1] + (1.0 - a[1]) * k)
            elif b:
                out[fid] = (b, k)
            elif a and k < 1.0:
                out[fid] = (a[0], a[1] * (1.0 - k))
        return out

    # ------------------------------------------------------------------ timeline
    def _find(self, track) -> str:
        """The key of this track's timeline: its own, else one saved under the same title and
        artist (another USB stick), else where a new one would go."""
        key = track_key(track)
        if not key:
            return ""
        title = _text(getattr(track, "title", "")).casefold()
        t = self.timelines.get(key)
        if t is not None and (not t["title"] or t["title"].casefold() == title):
            return key
        if title:
            artist = _text(getattr(track, "artist", "")).casefold()
            for k, t in self.timelines.items():
                if t["title"].casefold() == title and t["artist"].casefold() == artist:
                    return k
        if t is not None:           # same id, different track (another stick): don't mix them
            return ("t:" + _text(getattr(track, "title", "")) + "|" + _text(getattr(track, "artist", ""))).casefold()
        return key

    def _here(self):
        """(key, music) for the track the lights follow, if it has a beat grid and phrases."""
        m = self._music
        if m is None or not getattr(m, "phrases", None):
            return "", m
        return self._find(m.track), m

    def timeline_tick(self, music, now: float, killed: bool = False) -> None:
        """Called every frame with the music the engine follows. Fires the entries whose
        beat the playhead crossed since the last frame, only when playing forward."""
        with self._lock:
            self._music = music
            key, m = self._here()
            prev, self._tl_pos = self._tl_pos, ((key, m.beat) if key else None)
            t = self.timelines.get(key) if key else None
            if not (t and t["entries"] and self.timeline_on and m.playing and not killed
                    and prev and prev[0] == key):
                return
            a, b = prev[1], m.beat
            if not 0 < b - a <= JUMP_BEATS:
                return
            for e in t["entries"]:
                if a <= e["beat"] < b:
                    self._run(e, now)

    def _run(self, e: dict, now: float) -> None:
        try:
            if e["do"] == "goto":
                self.goto(e["pb"], e["cue"], now)
            else:
                getattr(self, e["do"])(e["pb"], now)
            ok = True
        except (KeyError, ValueError) as err:
            log.warning("Timeline entry at beat %s skipped: %s", e["beat"], err)
            ok = False
        self.fired = (self.fired + [{**e, "ok": ok}])[-5:]

    def _timeline_here(self, create: bool = False) -> dict:
        key, m = self._here()
        if not key:
            raise ValueError("Play a track with rekordbox phrases first")
        t = self.timelines.get(key)
        if t is None:
            if not create:
                raise ValueError("This track has no timeline yet")
            if len(self.timelines) >= MAX_TIMELINES:
                raise ValueError(f"Up to {MAX_TIMELINES} tracks can have a timeline")
            t = self.timelines[key] = {"title": "", "artist": "", "entries": []}
        t["title"], t["artist"] = _text(m.track.title), _text(m.track.artist)
        return t

    def add_entry(self, data: dict) -> None:
        """Add an entry to the timeline of the track playing now."""
        with self._lock:
            e = clean_entry(data, self.cues)
            t = self._timeline_here(create=True)
            if e in t["entries"]:
                return
            if len(t["entries"]) >= MAX_ENTRIES:
                raise ValueError(f"Up to {MAX_ENTRIES} entries a track")
            t["entries"] = sorted(t["entries"] + [e], key=lambda x: (x["beat"], x["pb"]))
            self._save()

    def delete_entry(self, index) -> None:
        with self._lock:
            t = self._timeline_here()
            try:
                i = int(index)
                if i < 0:
                    raise IndexError
                del t["entries"][i]
            except (TypeError, ValueError, IndexError):
                raise KeyError(index) from None
            if not t["entries"]:
                self.timelines = {k: v for k, v in self.timelines.items() if v is not t}
            self._save()

    def set_timeline_on(self, on: bool) -> None:
        with self._lock:
            self.timeline_on = bool(on)
            self._save()

    def describe_timeline(self) -> dict:
        with self._lock:
            key, m = self._here()
            t = self.timelines.get(key) if key else None
            out = {"on": self.timeline_on, "saved": len(self.timelines), "fired": list(self.fired),
                   "available": bool(key), "entries": [dict(e) for e in t["entries"]] if t else []}
            if m is not None:
                out.update(playing=bool(m.playing), beat=round(m.beat, 2), bpm=m.bpm, source=m.source,
                           track={"title": m.track.title, "artist": m.track.artist, "deck": m.track.deck},
                           phrases=[asdict(p) for p in m.phrases] if key else [])
            return out

    # ------------------------------------------------------------------ the frame
    def frame(self, show, order, now: float) -> Optional[CueFrame]:
        """Merge every running playback for this frame. None when nothing is running and no
        group is Manual, so the engine's output passes through untouched."""
        with self._lock:
            running = sorted((p for p in self.playbacks if p.active), key=lambda p: p.order)
            manual = any(m == "manual" for m in self.modes.values())
            if not running and not manual:
                return None
            outs = [(p, self._output(p, now)) for p in running]
            merged: Dict[str, list] = {}       # fid -> [state, level, weight]
            strobing = set()
            for p, out in outs:
                for fid, (st, pres) in out.items():
                    w = p.fader * pres
                    if w <= 0:
                        continue
                    lv = st.intensity * w
                    cur = merged.get(fid)
                    if cur is None:
                        merged[fid] = [st, lv, w]
                    elif p.merge == "ltp":
                        cur[0] = lerp(cur[0], st, w)
                        cur[1] = cur[1] * (1.0 - w) + lv
                        cur[2] = max(cur[2], w)
                    else:
                        if lv >= cur[1]:
                            cur[0] = st
                        cur[1] = max(cur[1], lv)
                        cur[2] = max(cur[2], w)
                    if st.strobe_hz > 0 and lv > 0:
                        strobing.add((p.number, p.cue))
            fixtures = {}
            for f in order:
                mode = self.mode_of(f.groups)
                if mode == "auto" or _hazard(show, f):
                    continue
                got, lv, w = merged.get(f.id, (None, 0.0, 0.0))
                if mode == "blend" and w <= 0:
                    continue
                if got is None:         # Manual with nothing up: dark
                    got = LightState(intensity=0.0, color=(0.0, 0.0, 0.0))
                fixtures[f.id] = (got, lv, w, mode)
            self._strobe_key_now = frozenset(strobing)
            return CueFrame(self, fixtures, self._strobe_ok(now, bool(strobing)) and bool(strobing))

    def _strobe_ok(self, now: float, strobing: bool) -> bool:
        """A cue holding a strobe is a manual strobe hold: it lets go after MANUAL_MAX_S,
        and stays off until a different cue asks for strobe."""
        key = self._strobe_key_now if strobing else frozenset()
        if not key:
            self._strobe_since, self._strobe_key, self._strobe_blocked = 0.0, frozenset(), frozenset()
            return True
        if key != self._strobe_key:
            self._strobe_key, self._strobe_since = key, now
            if key != self._strobe_blocked:
                self._strobe_blocked = frozenset()
        if self._strobe_blocked == key:
            return False
        if now - self._strobe_since >= MANUAL_MAX_S:
            self._strobe_blocked = key
            return False
        return True

    # ------------------------------------------------------------------ state
    def is_active(self, number) -> bool:
        try:
            return self.pb(number).active
        except KeyError:
            return False

    def describe(self, now: Optional[float] = None) -> dict:
        now = self.clock() if now is None else now
        with self._lock:
            pbs = []
            for p in self.playbacks:
                self._output(p, now)          # lets a finished release go idle
                cue = self.cues.get(p.cue or "")
                pbs.append({**p.config(), "fader": round(p.fader, 3), "active": p.active,
                            "cue": p.cue, "cue_name": cue.name if cue else "", "index": p.index,
                            "next": p.cues[(p.index + 1) % len(p.cues)] if p.cues and p.active else
                            (p.cues[0] if p.cues else None),
                            "paused": p.paused_at is not None, "releasing": p.release_t0 is not None,
                            "progress": round(p.progress(now), 3) if p.active else 0.0})
            return {"cues": [c.summary() for c in self.cues.values()], "playbacks": pbs,
                    "modes": dict(self.modes), "default_mode": DEFAULT_MODE, "tags": list(TAGS),
                    "limits": {"playbacks": PLAYBACKS, "cues": MAX_CUES, "fade_s": MAX_FADE_S,
                               "delay_s": MAX_DELAY_S},
                    "strobe_held_off": bool(self._strobe_blocked),
                    "timeline": self.describe_timeline()}


def _hazard(show, f) -> bool:
    try:
        return bool(show.library.get(f.profile).hazard)
    except KeyError:
        return True


def clean(data) -> Tuple[Dict[str, Cue], List[dict], Dict[str, str]]:
    """Check a cues document (from cues.json, a venue, or an imported venue file)."""
    if not isinstance(data, dict):
        raise ValueError("Bad cue data")
    if data.get("format", FORMAT) != FORMAT:
        raise ValueError("That isn't Beatwash cue data")
    if int(_f(data.get("version", VERSION), 0, 1e6, VERSION)) > VERSION:
        raise ValueError("Those cues were saved by a newer Beatwash; update first")
    cues: Dict[str, Cue] = {}
    for d in (data.get("cues") or [])[:MAX_CUES]:
        try:
            c = clean_cue(d)
        except ValueError:
            continue
        cues.setdefault(c.id, c)
    pbs = []
    raw: list = data["playbacks"] if isinstance(data.get("playbacks"), list) else []
    for n in range(PLAYBACKS):
        d = raw[n] if n < len(raw) and isinstance(raw[n], dict) else {}
        pbs.append({"name": " ".join(str(d.get("name") or "").split())[:40],
                    "cues": [str(c) for c in (d.get("cues") or []) if str(c) in cues][:MAX_CUES],
                    "merge": d.get("merge") if d.get("merge") in MERGES else "htp"})
    modes = {}
    if isinstance(data.get("modes"), dict):
        for g, m in data["modes"].items():
            if m in MODES and m != DEFAULT_MODE:
                modes[str(g)[:60]] = m
    return cues, pbs, modes


def clean_doc(data) -> dict:
    """A cues document reduced to what Beatwash keeps (for venue files)."""
    cues, pbs, modes = clean(data)
    return {"format": FORMAT, "version": VERSION, "cues": [c.to_dict() for c in cues.values()],
            "playbacks": [{"number": n + 1, **p} for n, p in enumerate(pbs)], "modes": modes,
            "timeline_on": bool(data.get("timeline_on", True)), "timelines": clean_timelines(data, cues)}
