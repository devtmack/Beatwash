# SPDX-License-Identifier: GPL-3.0-or-later
"""Direct control for AI agents (and scripts): one documented way in, with full readback.

An agent reads ``GET /api/agent`` to see exactly what the rig is getting (every fixture's
channel values and what they mean, what decides them, and anything else that changes them:
Kill, blackout, master, identify, curves, preview only, the cable's state). It then sends
``POST /api/agent`` commands. ``take`` (or any ``set``/``identify``/``channels``) starts an
agent hold: the music show stops driving the lights, every fixture the agent hasn't set is
dark, and nothing changes on its own until the agent sends another command or ``release``.

The hold sits under Kill, blackout and master like any source. It never drives fog,
haze or lasers, and a raw channel write can't start a fixture's strobe or built-in
programs. A hold lapses after ``minutes`` without a command (default ``HOLD_MINUTES``),
so a crashed agent can't freeze a gig. Live shows a banner while it holds, with a key that
hands the lights back. See docs/agent-control.md.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .render import LightState

if TYPE_CHECKING:
    from .patch import Patch, PatchedFixture
    from .show import Show

HOLD_MINUTES = 30.0        # a hold lapses this long after the agent's last command
MAX_MINUTES = 240.0
BLINK_HZ = 1.0             # identify "blink": one flash a second, well under the strobe cap
LOG_KEEP = 50

# Raw channel writes may only touch channels whose every value is a plain light setting.
# Strobe channels may only be put at their "open" value; program, generic and hazard
# channels (built-in shows, sound modes, fog, lasers) are never written.
RAW_ROLES = {"intensity", "intensity_fine", "red", "green", "blue", "white", "amber", "uv", "cyan",
             "magenta", "yellow", "lime", "pan", "pan_fine", "tilt", "tilt_fine", "color_wheel", "gobo",
             "gobo_rotation", "prism", "focus"}

COLOR_NAMES = {"white": (1.0, 1.0, 1.0), "red": (1.0, 0.0, 0.0), "green": (0.0, 1.0, 0.0),
               "blue": (0.0, 0.0, 1.0), "amber": (1.0, 0.5, 0.0), "black": (0.0, 0.0, 0.0)}

# Engine settings an agent may change. Arming fog or lasers and switching hazers on take
# the screen, like MIDI (safety rule 6).
ENGINE_KEYS = {"look", "energy", "speed", "tap_bpm", "hold", "strobe", "blackout", "flash", "fills",
               "color", "groups", "flash_groups", "next_scene", "music", "haze_level"}
NEVER_KEYS = {"laser", "confirm_above_heads", "fog", "fog_now", "haze"}


class AgentControl:
    """The agent hold. ``Show.compute`` asks ``states()`` each frame: None means no hold."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.holding = False
        self.agent = ""
        self.since = 0.0            # wall clock, for people
        self.minutes = HOLD_MINUTES
        self._until = 0.0           # monotonic
        self.held: Dict[str, LightState] = {}
        self.blink: Dict[str, float] = {}           # fixture id -> blink Hz
        self.raw: Dict[str, Dict[int, int]] = {}    # fixture id -> {channel index: value}
        self.log: deque = deque(maxlen=LOG_KEEP)
        self.last = ""

    # ------------------------------------------------------------------ state
    def note(self, text: str, who: str = "") -> None:
        with self._lock:
            self.last = text
            self.log.append({"at": time.strftime("%H:%M:%S"), "time": round(time.time(), 1),
                             "by": who or self.agent or "agent", "text": text})

    def take(self, agent: str = "", minutes: Optional[float] = None) -> None:
        with self._lock:
            if not self.holding:
                self.since = time.time()
                self.held, self.blink, self.raw = {}, {}, {}
            self.holding = True
            if agent:
                self.agent = agent[:40]
            if minutes is not None:
                self.minutes = max(1.0, min(MAX_MINUTES, float(minutes)))
            self._until = time.monotonic() + self.minutes * 60

    def release(self, why: str = "", who: str = "") -> bool:
        with self._lock:
            was = self.holding
            self.holding = False
            self.held, self.blink, self.raw = {}, {}, {}
            if was:
                self.note(why or "Released: the music show drives the lights again", who)
            return was

    def states(self, patch: "Patch", now: float) -> Optional[Dict[str, LightState]]:
        """What the hold shows this frame, or None when the agent isn't holding."""
        with self._lock:
            if not self._still_holding():
                return None
            out: Dict[str, LightState] = {}
            for f in patch.fixtures:
                st = self.held.get(f.id)
                if st is None:
                    out[f.id] = LightState(intensity=0.0, color=(0.0, 0.0, 0.0))
                    continue
                st = st.copy()
                hz = self.blink.get(f.id)
                if hz and (now * hz) % 1.0 >= 0.5:
                    st.intensity = 0.0
                out[f.id] = st
            return out

    def _still_holding(self) -> bool:
        if self.holding and time.monotonic() > self._until:
            self.release(f"The hold lapsed after {self.minutes:g} minutes without a command, "
                         "so the music show took the lights back")
        return self.holding

    def raw_for(self, fid: str) -> Optional[Dict[int, int]]:
        with self._lock:
            return dict(self.raw[fid]) if self.holding and fid in self.raw else None

    def summary(self) -> dict:
        """The small part every Live page gets each frame."""
        with self._lock:
            self._still_holding()
            left = max(0.0, self._until - time.monotonic()) if self.holding else 0.0
            return {"holding": self.holding, "agent": self.agent, "last": self.last,
                    "since": round(self.since, 1) if self.holding else None,
                    "expires_in_s": round(left), "lit": sorted(self.held)}


# ---------------------------------------------------------------------- commands
def command(show: "Show", engine, data: dict, who: str = "") -> dict:
    """Run one agent command. Raises ValueError with a plain reason on bad input."""
    if not isinstance(data, dict):
        raise ValueError("Send a JSON object like {\"do\": \"status\"}")
    ag: AgentControl = show.agent
    do = str(data.get("do") or "")
    name = str(data.get("agent") or "").strip()[:40]
    if name and do != "release":     # the Live page's release key names itself, not the agent
        ag.agent = name
    who = name or who
    if do == "status":
        return readback(show, engine)
    if do == "take":
        _take(show, data)
        ag.note("Took control: the music show is paused and every light is dark until set", who)
    elif do == "release":
        if not ag.release(who=who):
            ag.note("Release asked, but the agent wasn't holding", who)
    elif do in ("set", "clear"):
        fixtures = _targets(show.patch, data)
        st = None
        if do == "set":
            for f in fixtures:
                _no_hazard(show, f)
            st = _state(data)          # check everything before taking the lights
        _take(show, data)
        if do == "clear" or st is None:
            with ag._lock:
                for f in fixtures:
                    ag.held.pop(f.id, None)
                    ag.blink.pop(f.id, None)
                    ag.raw.pop(f.id, None)
            ag.note(f"Set {_names(fixtures)} dark", who)
        else:
            with ag._lock:
                for f in fixtures:
                    ag.held[f.id] = st.copy()
                    ag.blink.pop(f.id, None)
            ag.note(f"Set {_names(fixtures)} to {_describe_state(st)}, steady", who)
    elif do == "identify":
        fixtures = _targets(show.patch, data)
        if len(fixtures) != 1:
            raise ValueError("Identify takes one fixture")
        f = fixtures[0]
        _no_hazard(show, f)
        blink = bool(data.get("blink", False))
        _take(show, data)
        with ag._lock:
            ag.held = {f.id: LightState(intensity=1.0, color=(1.0, 1.0, 1.0))}
            ag.blink = {f.id: BLINK_HZ} if blink else {}
            ag.raw = {}
        ag.note(f"Identify {f.name}: full white, {'blinking once a second' if blink else 'steady'}; "
                "every other light dark", who)
    elif do == "channels":
        fixtures = _targets(show.patch, data)
        if len(fixtures) != 1:
            raise ValueError("Channels takes one fixture")
        f = fixtures[0]
        values = _raw_values(show, f, data.get("values"))
        _take(show, data)
        with ag._lock:
            cur = ag.raw.setdefault(f.id, {})
            for i, v in values.items():
                if v is None:
                    cur.pop(i, None)
                else:
                    cur[i] = v
            if not cur:
                ag.raw.pop(f.id, None)
        shown = ", ".join(f"ch {i + 1}={'auto' if v is None else v}" for i, v in sorted(values.items()))
        ag.note(f"{f.name} raw channels: {shown}", who)
    elif do == "kill":
        on = bool(data.get("on", True))
        show.killed = on
        ag.note("Kill on: every channel 0" if on else "Kill off: output restored", who)
    elif do == "master":
        if "value" not in data:
            raise ValueError("Send a master value from 0 to 1")
        show.master = max(0.0, min(1.0, float(data["value"])))
        ag.note(f"Master {round(show.master * 100)}%", who)
    elif do == "engine":
        _engine(engine, data, ag, who)
    elif do == "effect":
        _effect(engine, data, ag, who)
    else:
        raise ValueError("Unknown command. Use one of: status, take, set, clear, identify, channels, "
                         "release, kill, master, engine, effect")
    show.wait_frame()       # so the readback below is what the rig gets after this command
    return readback(show, engine)


def _take(show: "Show", data: dict) -> None:
    minutes = data.get("minutes")
    if minutes is not None and not isinstance(minutes, (int, float)):
        raise ValueError("minutes must be a number")
    was = show.agent.holding
    show.agent.take(minutes=minutes)
    if not was:
        show.identify = None       # the Patch page's blink would fight the agent's values


def _targets(patch: "Patch", data: dict) -> List["PatchedFixture"]:
    if data.get("all"):
        return list(patch.fixtures)
    if "group" in data:
        g = str(data["group"]).lower()
        found = [f for f in patch.fixtures if g in (x.lower() for x in f.groups)]
        if not found:
            groups = sorted({x for f in patch.fixtures for x in f.groups})
            raise ValueError(f"No fixtures in group {data['group']!r}. Groups: {', '.join(groups) or 'none'}")
        return found
    want = data.get("fixtures", data.get("fixture"))
    if isinstance(want, str):
        want = [want]
    if not isinstance(want, list) or not want:
        raise ValueError("Say which fixtures: \"fixture\": id, \"fixtures\": [ids], \"group\": name or \"all\": true")
    out = []
    for w in want:
        key = str(w).strip().lower()
        f = next((f for f in patch.fixtures if f.id.lower() == key or f.name.lower() == key), None)
        if f is None:
            ids = ", ".join(f"{x.id} ({x.name})" for x in patch.fixtures)
            raise ValueError(f"No fixture {w!r}. Fixtures: {ids}")
        if f not in out:
            out.append(f)
    return out


def _no_hazard(show: "Show", f: "PatchedFixture") -> None:
    try:
        hazard = show.library.get(f.profile).hazard
    except KeyError:
        return
    if hazard:
        raise ValueError(f"{f.name} is a {hazard} fixture. Agents never drive fog, haze or lasers; "
                         "those take the screen")


def _unit(data: dict, key: str, default: float) -> float:
    v = data.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{key} must be a number from 0 to 1")
    return max(0.0, min(1.0, float(v)))


def _color(v: Any) -> tuple:
    if isinstance(v, str):
        s = v.strip().lower()
        if s in COLOR_NAMES:
            return COLOR_NAMES[s]
        if len(s) == 7 and s[0] == "#":
            try:
                return tuple(int(s[i:i + 2], 16) / 255 for i in (1, 3, 5))
            except ValueError:
                pass
    if isinstance(v, list) and len(v) == 3 and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in v):
        return tuple(max(0.0, min(1.0, float(c))) for c in v)
    raise ValueError(f"color must be #rrggbb, [r, g, b] from 0 to 1, or one of {', '.join(COLOR_NAMES)}")


def _state(data: dict) -> LightState:
    color = _color(data.get("color", "white"))
    st = LightState(intensity=_unit(data, "dimmer", 1.0), color=color,
                    white=_unit(data, "white", 0.0), amber=_unit(data, "amber", 0.0), uv=_unit(data, "uv", 0.0),
                    pan=_unit(data, "pan", 0.5), tilt=_unit(data, "tilt", 0.5))
    return st


def _describe_state(st: LightState) -> str:
    hexc = "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in st.color)
    extra = [f"{k} {round(getattr(st, k) * 100)}%" for k in ("white", "amber", "uv") if getattr(st, k) > 0]
    return f"{hexc} at {round(st.intensity * 100)}%" + (f" ({', '.join(extra)})" if extra else "")


def _names(fixtures) -> str:
    return ", ".join(f.name for f in fixtures)


def _raw_values(show: "Show", f: "PatchedFixture", values: Any) -> Dict[int, Optional[int]]:
    """{channel number (1-based, as in the manual) or channel name: 0..255 or null}."""
    if not isinstance(values, dict) or not values:
        raise ValueError("values maps a channel number (1 = the fixture's first channel) or name to 0..255, "
                         "or null to hand it back")
    prof = show.library.get(f.profile)
    if prof.hazard or prof.laser_part:
        raise ValueError(f"{f.name} has fog, haze or laser channels, so agents can't write its channels directly")
    mode = f.channels(show.library)
    out: Dict[int, Optional[int]] = {}
    for k, v in values.items():
        idx = None
        if isinstance(k, str) and k.strip().isdigit():
            idx = int(k) - 1
        else:
            idx = next((i for i, c in enumerate(mode.channels) if c.key.lower() == str(k).strip().lower()), None)
        if idx is None or not 0 <= idx < len(mode.channels):
            names = ", ".join(f"{i + 1} {c.key}" for i, c in enumerate(mode.channels))
            raise ValueError(f"{f.name} has no channel {k!r}. Channels: {names}")
        ch = mode.channels[idx]
        if v is None:
            out[idx] = None
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 255:
            raise ValueError(f"Channel {idx + 1} ({ch.key}) needs a whole number from 0 to 255")
        if ch.role == "strobe":
            from .render import _strobe_value
            open_v = _strobe_value(ch, 0.0)
            if v != open_v:
                raise ValueError(f"Channel {idx + 1} ({ch.key}) is a strobe channel; agents may only set it to "
                                 f"its open value {open_v}. Strobing goes through the engine's limits")
        elif ch.role == "intensity":
            lo, hi, _ = ch.level_range()
            if not lo <= v <= hi:
                raise ValueError(f"Channel {idx + 1} ({ch.key}) is only a dimmer from {lo} to {hi}; "
                                 "other values strobe or run programs")
        elif ch.role not in RAW_ROLES:
            raise ValueError(f"Channel {idx + 1} ({ch.key}) is a {ch.role} channel, which can start built-in "
                             "programs, sound modes or effects. Agents leave it at its default")
        out[idx] = v
    return out


def _engine(engine, data: dict, ag: AgentControl, who: str) -> None:
    if engine is None:
        raise ValueError("The live engine isn't running")
    changes = data.get("settings")
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Send {\"do\": \"engine\", \"settings\": {...}} with look, energy, speed and so on")
    banned = sorted(set(changes) & NEVER_KEYS)
    if banned:
        raise ValueError(f"Agents can't change {', '.join(banned)}: arming fog or lasers and turning hazers on "
                         "take the screen")
    unknown = sorted(set(changes) - ENGINE_KEYS)
    if unknown:
        raise ValueError(f"Unknown engine settings {', '.join(unknown)}. Allowed: {', '.join(sorted(ENGINE_KEYS))}")
    from .controls import change_engine
    change_engine(engine, changes)
    ag.note("Engine: " + ", ".join(f"{k}={changes[k]}" for k in sorted(changes)), who)


def _effect(engine, data: dict, ag: AgentControl, who: str) -> None:
    if engine is None or engine.user_effects is None:
        raise ValueError("Effects aren't available")
    if data.get("off"):
        engine.set_preview(None, time.monotonic())
        ag.note("Effect preview stopped", who)
        return
    if ag.holding:
        raise ValueError("Release the hold first: an effect runs on the music show")
    from .engine.user_effects import BEAM, compile_layers
    try:
        eff = engine.user_effects.get(str(data.get("id") or ""))
    except KeyError:
        ids = ", ".join(e["id"] for e in engine.user_effects.list())
        raise ValueError(f"No saved effect {data.get('id')!r}. Saved effects: {ids or 'none'}") from None
    engine.set_preview(compile_layers(eff), time.monotonic(), eff["name"], eff.get("movers", ""),
                       {k: eff[k] for k in BEAM if k in eff})
    from .engine.core import PREVIEW_S
    ag.note(f"Effect {eff['name']} running for {PREVIEW_S:g} s (send it again to keep it going)", who)


# ---------------------------------------------------------------------- readback
def _meaning(ch, v: int) -> str:
    r = next((r for r in ch.ranges if r.lo <= v <= r.hi), None)
    if r is None:
        return ""
    return r.detail or r.comment or r.kind


def _plain(means: str) -> bool:
    """A program channel value that leaves the fixture under DMX control."""
    m = means.lower()
    return any(w in m for w in ("direct", "no function", "nofunction", "off", "manual", "dmx"))


def _workers(show: "Show") -> list:
    found: list = []
    for out in show.outputs:
        found.extend(out.workers() if hasattr(out, "workers") else [out])
    return found


def readback(show: "Show", engine=None, fixture: str = "") -> dict:
    """Everything that decides what the rig gets right now, and the values it gets."""
    ag = show.agent
    frames = show.frames
    master = show.master
    killed, blackout, preview = show.killed, show.blackout(), show.preview_only
    summary = ag.summary()
    if killed:
        driver = "kill"
    elif blackout:
        driver = "blackout"
    elif summary["holding"]:
        driver = "agent"
    else:
        driver = show.source.name
    notes: List[str] = []
    if killed:
        notes.append("Kill is on: every channel is 0 until someone restores it.")
    if blackout:
        notes.append("Blackout is on (Live): every channel is 0.")
    if preview:
        notes.append("Preview only is on: the cable and network outputs get zeros; these values reach only the screen.")
    if summary["holding"]:
        notes.append("Agent hold: the music show is paused. Fixtures the agent hasn't set are dark and nothing "
                     f"changes on its own. It lapses in {summary['expires_in_s']} s without a command.")
    elif driver == "live":
        notes.append("The live engine drives the lights from the music: values change every frame.")
    elif driver not in ("kill", "blackout"):
        notes.append(f"The {driver} source drives the lights.")
    if show.identify:
        name = next((f.name for f in show.patch.fixtures if f.id == show.identify), show.identify)
        notes.append(f"Identify (Patch page) is blinking {name} white at 2 Hz over everything else.")
    if master < 1.0:
        notes.append(f"Master is at {round(master * 100)}%: every fixture's intensity is scaled by it.")
    eng = None
    if engine is not None:
        st = engine.settings
        for key, text in (("flash", "Flash is held: every light full white."),
                          ("strobe", "The strobe key is held."),
                          ("hold", "Hold is on: the engine keeps its current scene.")):
            if getattr(st, key) and not summary["holding"]:     # the hold pauses the engine's own keys
                notes.append(text)
        if st.groups and not summary["holding"]:
            notes.append("Group levels below full: " + ", ".join(f"{g} {round(v * 100)}%" for g, v in st.groups.items()))
        if st.color and not summary["holding"]:
            notes.append(f"Colour override {st.color} is on.")
        d = engine.describe()
        m = d["music"]
        eng = {"look": st.look, "energy": st.energy, "speed": st.speed, "tap_bpm": st.tap_bpm,
               "hold": st.hold, "flash": st.flash, "strobe": st.strobe, "blackout": st.blackout,
               "color": st.color, "groups": dict(st.groups),
               "scene": ({"name": d["scene"]["name"], "section": d["scene"]["section"],
                          "layers": d["scene"]["layers"]} if d["scene"] else None),
               "preview": d["preview"], "music_source": d["music_source"],
               "playing": m.get("playing"), "bpm": m.get("bpm"),
               "track": {"title": m.get("track", {}).get("title"), "artist": m.get("track", {}).get("artist")}
               if isinstance(m.get("track"), dict) else None,
               "fog_armed": d["fog"].get("armed"), "laser_armed": d["laser"].get("armed"), "laser_on": d["laser"]["on"],
               "haze": d["haze"]}
    outputs = show.describe_outputs()
    for o in outputs:
        if o.get("kind") == "usb-dmx" and not o.get("connected", True):
            notes.append("The USB-DMX cable isn't connected: the lights get nothing.")
    timing = {}
    for w in _workers(show):
        t = getattr(w, "timing", None)
        if t is not None:
            timing[str(getattr(w, "port", "") or w.kind)] = t.summary()
    health = show.health()
    if health["errors"]:
        notes.append(f"{health['errors']} errors so far; last: {health['last_error']}")
    fixtures: List[dict] = []
    programs: Dict[tuple, List[str]] = {}
    for f in show.patch.fixtures:
        if fixture and fixture.lower() not in (f.id.lower(), f.name.lower()):
            continue
        try:
            prof = show.library.get(f.profile)
            mode = f.channels(show.library)
        except KeyError:
            fixtures.append({"id": f.id, "name": f.name, "error": "profile or mode missing"})
            continue
        frame = frames.get(f.universe, b"")
        chans: List[dict] = []
        for i, ch in enumerate(mode.channels):
            pos = f.address - 1 + i
            v = frame[pos] if pos < len(frame) else 0
            chans.append({"ch": i + 1, "dmx": f.address + i, "name": ch.key, "role": ch.role, "value": v,
                          "means": _meaning(ch, v)})
            means = _meaning(ch, v)
            if ch.role == "program" and not killed and not blackout and not _plain(means):
                programs.setdefault((i, ch.key, v, means), []).append(f.name)
        if summary["holding"]:
            by = "agent" if f.id in summary["lit"] or ag.raw_for(f.id) else "agent (dark)"
        else:
            by = driver
        if show.identify == f.id:
            by = "identify"
        if f.curve != "linear":
            notes.append(f"{f.name} uses the {f.curve} brightness curve: its dimmer reads lower than asked below full.")
        fixtures.append({"id": f.id, "name": f.name, "universe": f.universe, "address": f.address,
                         "profile": f.profile, "mode": mode.name, "groups": f.groups, "curve": f.curve,
                         "hazard": prof.hazard, "driven_by": by, "channels": chans})
    for (i, key, v, means), names in programs.items():
        notes.append(f"{', '.join(names)}: channel {i + 1} ({key}) is {v}, which the profile reads as "
                     f"'{means or 'unknown'}'. If the fixture runs a built-in program there, it changes on its own.")
    return {"control": {**summary, "minutes": ag.minutes, "log": list(ag.log)[-10:]},
            "driver": driver, "killed": killed, "blackout": blackout, "preview_only": preview, "master": master,
            "identify": show.identify, "engine": eng, "outputs": outputs, "timing": timing,
            "loop": health["loop"], "notes": notes, "fixtures": fixtures}
