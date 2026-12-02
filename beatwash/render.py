# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn per-fixture light states into DMX channel values."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Optional

from .fixtures import LASER_KEY, STROBE_PANEL_KEY, Channel, Mode, Range, hz_of


def _clamp(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _byte(x: float) -> int:
    return int(round(_clamp(x) * 255))


@dataclass
class LightState:
    """What a fixture should look like right now, independent of its channels.

    Values are 0..1. ``color`` is RGB. ``white``/``amber``/``uv`` are extra emitters
    used only on fixtures that have them. ``strobe_hz`` asks for the fixture's own
    strobe; the engine usually strobes in software instead (more predictable).
    """
    intensity: float = 0.0
    color: tuple = (1.0, 1.0, 1.0)
    white: float = 0.0
    amber: float = 0.0
    uv: float = 0.0
    strobe_hz: float = 0.0
    pan: float = 0.5
    tilt: float = 0.5
    fog: float = 0.0
    extra: Dict[str, float] = field(default_factory=dict)
    pixels: tuple = ()       # ((RGB, level multiplier), ...) in the profile's physical pixel order
    haze: float = 0.0        # a hazer's steady output level
    # Spots with a gobo wheel, gobo rotation, prism or focus channel (``_beam_values``).
    gobo: int = 0            # 0 = open, n = the nth gobo on the wheel (wraps round a smaller wheel)
    gobo_spin: float = 0.0   # 0 = still, up to 1 = the fastest clockwise turn
    prism: bool = False
    focus: Optional[float] = None    # 0 near .. 1 far; None leaves the fixture's own default

    def copy(self) -> "LightState":
        return LightState(self.intensity, tuple(self.color), self.white, self.amber, self.uv,
                          self.strobe_hz, self.pan, self.tilt, self.fog, dict(self.extra), self.pixels, self.haze,
                          self.gobo, self.gobo_spin, self.prism, self.focus)


BLACK = LightState(intensity=0.0, color=(0.0, 0.0, 0.0))

# Per-fixture brightness curves: level -> level ** gamma. Cheap LED fixtures bunch up near
# full at low levels, so a higher gamma makes the bottom half of a fade usable. 0 and 1 map to
# themselves, so a curve never lights a dark fixture or dims a full one.
CURVES = {"linear": 1.0, "soft": 1.5, "medium": 2.2, "deep": 3.0}


def apply_curve(state: LightState, curve: str) -> LightState:
    """``state`` with its intensity (and per-pixel levels) run through ``curve``."""
    g = CURVES.get(curve, 1.0)
    if g == 1.0:
        return state
    s = state.copy()
    s.intensity = _clamp(s.intensity) ** g
    if s.pixels:
        s.pixels = tuple((c, _clamp(lv) ** g) for c, lv in s.pixels)
    return s


def render_mode(mode: Mode, state: Optional[LightState], pull_white: bool = True) -> bytes:
    """Channel values for one fixture in ``mode`` showing ``state``.

    With a master dimmer channel, color channels carry the hue and the dimmer the
    level. Without one, the level is folded into the color channels.
    If the fixture has a white emitter and ``pull_white`` is on, the common part of
    R, G and B is moved to white, which gives brighter, cleaner pastels and whites.
    """
    s = state or BLACK
    r, g, b = (_clamp(c) for c in s.color)
    if s.intensity <= 0:          # dark means every emitter at 0, not just the dimmer
        r = g = b = 0.0
        s = LightState(0.0, (0.0, 0.0, 0.0), 0.0, 0.0, 0.0, 0.0, s.pan, s.tilt, s.fog, s.extra, haze=s.haze,
                       gobo=s.gobo, gobo_spin=s.gobo_spin, prism=s.prism, focus=s.focus)
    w = _clamp(s.white)
    plan = _plan(mode)
    if pull_white and plan.white_emitter:
        common = min(r, g, b)
        r, g, b = r - common, g - common, b - common
        w = _clamp(w + common)
    has_master = plan.has_master
    level = _clamp(s.intensity)
    scale = 1.0 if has_master else level
    colors = {"red": r, "green": g, "blue": b, "white": w,
              "amber": _clamp(s.amber), "uv": _clamp(s.uv),
              # subtractive mixing for CMY fixtures
              "cyan": 1 - r, "magenta": 1 - g, "yellow": 1 - b, "lime": 0.0}
    out = bytearray(mode.footprint)
    fine: dict = {}    # coarse channel key -> 16-bit value, for its fine channel
    has_fine = plan.has_fine
    mixes = plan.mixes
    for i, ch in enumerate(mode.channels):
        role = ch.role
        if role == "intensity":
            out[i] = _level_value(ch, level, fine, ch.key in has_fine)
        elif role in ("pan", "tilt"):
            v = _clamp(s.pan if role == "pan" else s.tilt)
            fine[ch.key] = int(round(v * 65535))
            out[i] = fine[ch.key] >> 8 if ch.key in has_fine else _byte(v)
        elif role in ("intensity_fine", "pan_fine", "tilt_fine"):
            out[i] = 0     # filled in below, once the coarse channel is known
        elif role == "color_wheel":
            out[i] = ch.default if mixes and i not in plan.own_wheels else _wheel_value(ch, (r, g, b), w)
        elif role in colors:
            v = colors[role]
            if role in ("cyan", "magenta", "yellow"):
                v = 1 - (1 - v) * scale
            else:
                v = v * scale
            out[i] = _byte(v)
        elif role == "strobe":
            out[i] = _strobe_value(ch, s.strobe_hz)
        elif role == "fog":
            out[i] = _byte(s.fog)
        elif role == "haze":
            out[i] = _byte(s.haze)
        elif ch.key in s.extra:
            out[i] = _byte(s.extra[ch.key])
        else:
            out[i] = ch.default
    for i, ch in plan.fines:
        if ch.fine_of in fine:
            out[i] = fine[ch.fine_of] & 0xFF
    for i, kind, data in plan.beam:
        out[i] = _beam_value(kind, data, s)
    if len(mode.pixels) > 1:
        _render_pixels(mode, s, out, pull_white)
    if plan.parts:
        _render_parts(mode, s, out)
    return bytes(out)


class _Plan:
    """What render_mode needs to know about a mode's channels that never changes once the
    profile is loaded, worked out on its first frame instead of on every frame."""
    __slots__ = ("white_emitter", "has_master", "has_fine", "mixes", "own_wheels", "fines", "parts",
                 "laser_can_stop_strobing", "part_channels", "beam")

    def __init__(self, mode: Mode) -> None:
        chans = mode.channels
        # A strobe panel's white channel isn't the fixture's white emitter (GigBAR-style bars).
        self.white_emitter = any(c.role == "white" and not STROBE_PANEL_KEY.search(c.key)
                                 and not LASER_KEY.search(c.key) for c in chans)
        self.has_master = any(c.role == "intensity" and not _part_dimmer(mode, c) for c in chans)
        self.has_fine = frozenset(c.fine_of for c in chans if c.fine_of)
        self.mixes = any(mode.has(c) for c in ("red", "green", "blue", "cyan", "magenta", "yellow"))
        self.own_wheels = frozenset(i for i, c in enumerate(chans) if c.role == "color_wheel" and _own_wheel(mode, c))
        self.fines = tuple((i, c) for i, c in enumerate(chans) if c.role.endswith("_fine"))
        self.parts = len(mode.pixels) > 1 or any(LASER_KEY.search(c.key) or DERBY_KEY.search(c.key) or
                                                 STROBE_PATTERN_KEY.search(c.key) for c in chans)
        # A laser strobe channel with no "no strobe" range (GigBAR Move+ ILS EU 52/30ch) would
        # strobe the laser at its slowest: such a laser stays off.
        self.laser_can_stop_strobing = all(
            any(r.kind == "NoFunction" or re.search(r"no strobe|\boff\b|blackout", _text(r), re.I) for r in ch.ranges)
            for ch in chans if LASER_KEY.search(ch.key) and re.search(r"strobe", ch.key, re.I))
        self.part_channels = tuple((i, c, kind) for i, c in enumerate(chans) if (kind := _part_kind(c)))
        self.beam = _beam_plan(chans)


# ---------------------------------------------------------------------------- gobo, prism, focus
_ROTATING_WHEEL = re.compile(r"rotat", re.I)


def _mid(r: Range) -> int:
    return (r.lo + r.hi) // 2


def _beam_plan(chans) -> tuple:
    """(index, kind, data) for the channels that pick a gobo, turn it, put the prism in or
    focus. Their "nothing asked" value is the channel's default (open, no prism, still), so
    a fixture looks as it always did until a look or an effect asks for more. With two gobo
    wheels only one is driven: the rotating one when the fixture can turn its gobos."""
    out: list = []
    gobos = [(i, c) for i, c in enumerate(chans) if c.role == "gobo"]
    spins = any(c.role == "gobo_rotation" for c in chans)
    if gobos:
        i, c = next(((i, c) for i, c in gobos if spins and _ROTATING_WHEEL.search(c.key)), gobos[0])
        slots = tuple(_mid(r) for r in c.ranges if r.kind == "WheelSlot" and r.slot == "Gobo")
        if slots:
            out.append((i, "gobo", (c.default, slots)))
    for i, c in enumerate(chans):
        if c.role == "gobo_rotation":
            cw = _clockwise(c)
            if cw is not None:
                out.append((i, "spin", (c.default, *cw)))
        elif c.role == "prism":
            on = next((r for r in c.ranges if r.kind == "Prism" and not re.search(r"\b(open|off|out)\b", _text(r), re.I)), None)
            if on is not None:
                off = next((r.lo for r in c.ranges if r.kind == "NoFunction" or
                            (r.kind == "Prism" and re.search(r"\b(open|off|out)\b", _text(r), re.I))), None)
                default = c.default if not on.lo <= c.default <= on.hi else (off if off is not None else 0)
                out.append((i, "prism", (default, _mid(on))))
        elif c.role == "focus":
            r = next((r for r in c.ranges if r.kind == "Focus"), None)
            out.append((i, "focus", (c.default, r.lo if r else 0, r.hi if r else 255)))
    return tuple(out)


_OTHER_WAY = re.compile(r"ccw|counter|anti|backward|reverse|left|random|no rot|stop|still|index", re.I)
_TURNS = re.compile(r"(?<!c)cw\b|clockwise|forward|right|rotat|spin|fast|slow", re.I)


def _clockwise(c: Channel):
    """(lo, hi, slow first) of the range that turns a gobo one way (clockwise or forward
    where the profile says), or None."""
    for r in c.ranges:
        text = f"{r.start} {r.end} {r.comment} {r.detail}"
        if r.hi > r.lo and _TURNS.search(text) and not _OTHER_WAY.search(text):
            fast_first = "fast" in r.start.lower() or re.search(r"fast\s*(to|>|-)", text, re.I) is not None
            return r.lo, r.hi, not fast_first
    return None


def _beam_value(kind: str, data: tuple, s: "LightState") -> int:
    if kind == "gobo":
        default, slots = data
        return slots[(s.gobo - 1) % len(slots)] if s.gobo > 0 else default
    if kind == "spin":
        default, lo, hi, slow_first = data
        k = _clamp(s.gobo_spin)
        if k <= 0:
            return default
        return round(lo + (hi - lo) * k) if slow_first else round(hi - (hi - lo) * k)
    if kind == "prism":
        return data[1] if s.prism else data[0]
    default, lo, hi = data
    return default if s.focus is None else round(lo + (hi - lo) * _clamp(s.focus))


def _part_kind(ch: Channel) -> str:
    """Which part of a multi-part fixture a channel drives, for _render_parts."""
    key = ch.key
    if LASER_KEY.search(key):
        return "laser"
    if STROBE_PATTERN_KEY.search(key):
        return "pattern"
    if STROBE_PANEL_KEY.search(key) and not DERBY_KEY.search(key) and ch.role in ("intensity", "white", "uv", "strobe") \
            and not re.search(r"\bpar|spot|beam|ring|strip|wash", key, re.I):
        return "uv panel" if re.search(r"\buv\b", key, re.I) else "panel"
    if DERBY_KEY.search(key) and ch.role in ("program", "generic", "program_speed"):
        return "derby"
    return ""


def _plan(mode: Mode) -> _Plan:
    plan = mode.__dict__.get("_render_plan")
    if plan is None:
        plan = mode.__dict__["_render_plan"] = _Plan(mode)
    return plan


PART_DIMMER_KEY = re.compile(r"spot|mover|moving head|\bheads?\b|beam|strobe (led|dimmer)|(white|uv) strobe|flash|laser", re.I)


def _multipart(mode: Mode) -> bool:
    """A GigBAR-style fixture: PARs beside derbies, a laser, strobe LEDs or spot heads."""
    keys = [c.key for c in mode.channels]
    return any(DERBY_KEY.search(k) or LASER_KEY.search(k) for k in keys) or (
        any(re.search(r"\bpars?\b", k, re.I) for k in keys) and
        any(re.search(r"spot|mover|moving head|beam|strobe led", k, re.I) for k in keys))


def _part_dimmer(mode: Mode, ch: Channel) -> bool:
    """The dimmer of one part of a multi-part fixture (a GigBAR's spot heads or strobe
    LEDs), not a master: the other parts' colours still carry their own level."""
    return bool(PART_DIMMER_KEY.search(ch.key)) and _multipart(mode)


def _off_value(ch) -> int:
    off = next((r for r in ch.ranges if r.kind == "NoFunction" or
                re.search(r"\boff\b|blackout|no strobe|stop", f"{r.detail} {r.comment}", re.I)), None)
    return off.lo if off else 0


# Set in a light state's ``extra`` while the engine's own strobe runs (it flashes the
# whole rig in software, on the beat). Strobe panels with no steady mode join in through
# their manual strobe range at its slowest speed, gated by those same flashes.
STROBE_GATE = "_strobe"

# Set only by ``Show.compute`` on a multi-part bar (``Profile.laser_part``) while lasers are
# armed, the engine has them on (drops) and the master is up: its built-in laser shows a
# steady colour instead of being held off. Never strobing, never a sound or auto show.
LASER_ON = "_laser_part_on"

# Parts of multi-part fixtures (GigBAR-style bars), found by channel name.
DERBY_KEY = re.compile(r"derby|derbies|moon ?flower|kinta", re.I)
STROBE_PATTERN_KEY = re.compile(r"strobes?\s*(pattern|program|control)", re.I)
# Derbies have no dimmer: they light (and turn) only while the look is at least this bright.
DERBY_ON = 0.15
DERBY_TURN = 0.3        # where in the rotate range a lit derby turns: slow and steady
_NAMED = {"red": (1, 0, 0), "green": (0, 1, 0), "blue": (0, 0, 1), "white": (1, 1, 1), "amber": (1, .75, 0)}
_AUTO_WORDS = re.compile(r"auto|program|sound|chase|jump|random", re.I)


def _text(r) -> str:
    return f"{r.detail} {r.comment}"


def _preset_rgb(r):
    """The colour a colour-macro range shows, from its hex colours or its name."""
    cols = [c for c in (_hex_rgb(h) for h in r.colors) if c is not None]
    if not cols:
        cols = [_NAMED[w] for w in re.findall(r"red|green|blue|white|amber", _text(r).lower())]
    if not cols or r.kind not in ("ColorPreset", "Effect", "Generic") or _AUTO_WORDS.search(_text(r)):
        return None
    return tuple(sum(c[i] for c in cols) / len(cols) for i in range(3))


def _derby_color_value(ch, rgb, white: float, lit: bool):
    """A derby's colour macro channel: the preset nearest the look, or its blackout when dark."""
    presets = [(r, c) for r in ch.ranges if (c := _preset_rgb(r)) is not None and max(c) > 0]
    if len(presets) < 3:
        return None                      # not a colour macro
    if not lit or (max(rgb) <= 0 and white <= 0):
        return _off_value(ch)
    if white > 0.5 or max(rgb) <= 0:
        rgb = (1.0, 1.0, 1.0)
    peak = max(rgb)
    want = tuple(c / peak for c in rgb)
    best = min(presets, key=lambda rc: sum((a - b / max(rc[1])) ** 2 for a, b in zip(want, rc[1])))[0]
    return (best.lo + best.hi) // 2


def _rotation_value(ch, lit: bool):
    """A derby motor: a slow turn while lit, stopped while dark."""
    stop = [r for r in ch.ranges if re.search(r"stop|hold|no movement|no function", _text(r) + " " + r.start, re.I)
            or r.kind == "NoFunction" or r.size <= 6]
    turn = [r for r in ch.ranges if r not in stop and r.size > 20]
    if not turn:
        return None
    if not lit:
        return stop[0].lo if stop else 0
    r = turn[0]
    return int(round(r.lo + DERBY_TURN * (r.hi - r.lo)))


def _pattern_value(ch, strobing: bool):
    """A strobe panel's pattern channel. Returns (value, panel may light). Never a built-in
    auto program (it would strobe outside Beatwash's limits): a steady "all on" range, or
    the manual strobe range while the look asks to strobe; otherwise the panel stays dark."""
    def is_auto(r):
        return r.kind in ("Effect", "Generic") and _AUTO_WORDS.search(_text(r)) or \
            re.search(r"program|auto", _text(r), re.I)
    steady = next((r for r in ch.ranges if re.search(r"all on|steady", _text(r), re.I)), None)
    manual = next((r for r in ch.ranges if r.kind == "ShutterStrobe" and r.detail.lower() not in ("open", "closed")
                   and not re.search(r"blackout|no function|all on", _text(r), re.I) and not is_auto(r)
                   and not re.search(r"sound", _text(r), re.I) and r.size >= 10), None)
    dark = next((r for r in ch.ranges if re.search(r"blackout|no function|closed", _text(r), re.I)
                 or r.kind == "NoFunction" or r.detail.lower() == "closed"), None)
    if strobing and manual is not None:
        return manual.lo, True
    if steady is not None:
        return steady.lo, True
    # No dark range (a GigBAR 2): rest on the manual strobe range with the panel's dimmer at
    # 0, never on a built-in program.
    rest = dark or manual
    return (rest.lo if rest else 0), False


def _dual_panel_value(ch, v: float, hz: float):
    """A strobe panel channel that is a dimmer at the bottom and a strobe speed above
    ("000-054 dimmer, 055-255 strobe"). Never lets a bright look spill into the strobe."""
    dim = next((r for r in ch.ranges if r.kind in ("Intensity", "ColorIntensity", "Generic") and r.lo == 0), None)
    if dim is None or dim.hi >= 250:
        return None
    if hz > 0 and v > 0:
        return _strobe_value(ch, hz)
    top = max((r.hi for r in ch.ranges if r.kind in ("Intensity", "ColorIntensity", "Generic") and r.lo <= dim.hi + 1),
              default=dim.hi)
    return int(round(_clamp(v) * min(top, dim.hi)))


_LASER_NOT_STEADY = re.compile(r"\boff\b|blackout|strobe|sound|auto|image|alternate|stop|program", re.I)


def _laser_on_value(ch, rgb) -> int:
    """A built-in laser's channel while armed lasers are on: a steady colour, its own slow
    movement, never its strobe."""
    off = _off_value(ch)
    if re.search(r"strobe", ch.key, re.I):
        return off
    if re.search(r"pattern|movement|rotat|speed|motion", ch.key, re.I):
        if any(re.search(r"stop|clockwise|rotat", f"{_text(r)} {r.start}", re.I) or r.kind == "Rotation"
               for r in ch.ranges):
            v = _rotation_value(ch, True)
            return off if v is None else v
        return ch.ranges[0].lo if ch.ranges else 0          # a fixed pattern
    steady = [r for r in ch.ranges if r.kind not in ("NoFunction", "ShutterStrobe", "StrobeSpeed")
              and not (r.lo <= off <= r.hi) and not _LASER_NOT_STEADY.search(_text(r))]
    if not steady:
        return off
    peak = max(rgb) or 1.0
    want = tuple(c / peak for c in rgb)

    def dist(r):
        names = re.findall(r"red|green|blue", _text(r).lower())
        if not names:
            return 5.0
        c = tuple(sum(_NAMED[n][i] for n in names) / len(names) for i in range(3))
        m = max(c)
        return sum((a - b / m) ** 2 for a, b in zip(want, c))

    best = min(steady, key=dist)
    return (best.lo + best.hi) // 2


def _render_parts(mode: Mode, s: LightState, out: bytearray) -> None:
    """Multi-part fixtures (GigBAR-style bars): a built-in laser is always held off, a
    strobe panel lights only with the white (or UV) in the look, at the fixture's level and
    never through a built-in strobe program, and derbies with a colour macro channel show
    the preset nearest the look and turn slowly while lit."""
    level = _clamp(s.intensity)
    white = _clamp(_clamp(s.white) + min(_clamp(c) for c in s.color)) if level > 0 else 0.0
    gate = s.extra.get(STROBE_GATE, 0.0) >= 0.5
    strobing = s.strobe_hz > 0 or gate
    panel_hz = s.strobe_hz if s.strobe_hz > 0 else (1.0 if gate else 0.0)
    lit = level >= DERBY_ON
    plan = _plan(mode)
    laser_on = s.extra.get(LASER_ON, 0.0) >= 0.5 and plan.laser_can_stop_strobing
    panel_ok = True
    for i, ch, kind in plan.part_channels:
        if kind == "pattern":
            out[i], ok = _pattern_value(ch, strobing)
            panel_ok = panel_ok and ok
    for i, ch, kind in plan.part_channels:
        if kind == "laser":
            out[i] = _laser_on_value(ch, s.color) if laser_on else _off_value(ch)
        elif kind in ("panel", "uv panel"):
            v = _clamp(s.uv) if kind == "uv panel" else white
            v = v * level if panel_ok else 0.0
            dual = _dual_panel_value(ch, v, panel_hz if panel_ok else 0.0)
            if dual is not None:
                out[i] = dual
            elif ch.role != "strobe":
                out[i] = _byte(v)
            elif gate and s.strobe_hz <= 0:
                out[i] = _strobe_value(ch, panel_hz)      # the panel's own speed, slowest
        elif kind == "derby":
            val = _derby_color_value(ch, s.color, _clamp(s.white), lit)
            if val is None:
                val = _rotation_value(ch, lit and max(s.color) > 0)
            if val is not None:
                out[i] = val


def _render_pixels(mode, state, out, pull_white):
    local_dimmers = {p.slots["intensity"] for p in mode.pixels if "intensity" in p.slots}
    global_dimmer = any(ch.role == "intensity" and i not in local_dimmers and not _part_dimmer(mode, ch)
                        for i, ch in enumerate(mode.channels))
    fine_slots = {ch.fine_of: i for i, ch in enumerate(mode.channels) if ch.role == "intensity_fine"}
    level = _clamp(state.intensity)
    for i, pixel in enumerate(mode.pixels):
        color, gain = state.pixels[i] if i < len(state.pixels) else (state.color, 1.0)
        gain = _clamp(gain)
        r, g, b = (_clamp(v) for v in color)
        w = _clamp(state.white)
        if pull_white and "white" in pixel.slots:
            common = min(r, g, b)
            r, g, b, w = r - common, g - common, b - common, _clamp(w + common)
        dimmer = pixel.slots.get("intensity")
        scale = gain if global_dimmer else level * gain
        if dimmer is not None:
            ch = mode.channels[dimmer]
            fine_index = fine_slots.get(ch.key)
            fine = {}
            out[dimmer] = _level_value(ch, scale, fine, fine_index is not None)
            if fine_index is not None and ch.key in fine:
                out[fine_index] = fine[ch.key] & 255
            scale = 1.0
        if level <= 0 or gain <= 0:
            scale = 0.0
        elif global_dimmer and dimmer is None:
            scale = gain
        values = {"red": r, "green": g, "blue": b, "white": w,
                  "amber": state.amber, "uv": state.uv, "lime": 0.0}
        for role, index in pixel.slots.items():
            if role != "intensity":
                out[index] = _byte(values[role] * scale)


def _level_value(ch: Channel, level: float, fine: dict, sixteen_bit: bool) -> int:
    lo, hi, rev = ch.level_range()
    t = 1.0 - level if rev else level
    if (lo, hi) == (0, 255):
        fine[ch.key] = int(round(t * 65535))
        return fine[ch.key] >> 8 if sixteen_bit else _byte(t)
    return int(round(lo + t * (hi - lo)))


def _hex_rgb(h: str):
    h = h.lstrip("#")
    try:
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return None


def _own_wheel(mode: Mode, ch: Channel) -> bool:
    """A colour wheel on a head with no colour mixing of its own (a GigBAR's spot heads),
    beside other parts that do mix: the wheel still follows the look."""
    if not ch.pixel and not re.search(r"spot|head|mover|beam", ch.key, re.I):
        return False
    same = [c for c in mode.channels if c.pixel == ch.pixel] if ch.pixel else []
    return not any(c.role in ("red", "green", "blue") for c in same)


def _wheel_value(ch: Channel, rgb, white: float) -> int:
    """Pick the color wheel slot closest to the wanted color (open/white for pastels)."""
    if white > 0.5 or max(rgb) <= 0:
        rgb = (1.0, 1.0, 1.0)
    peak = max(rgb)
    want = tuple(c / peak for c in rgb)
    best, best_d = None, 9.0
    for rg in ch.ranges:
        if rg.kind != "WheelSlot" or not rg.colors:
            continue
        c = _hex_rgb(rg.colors[0])
        if c is None:
            continue
        d = sum((a - b) ** 2 for a, b in zip(want, c))
        if d < best_d - 1e-9:
            best, best_d = rg, d
    if best is None:
        return ch.default
    return (best.lo + best.hi) // 2


def _strobe_value(ch, hz: float) -> int:
    open_range = ch.value_for("ShutterStrobe", "Open")
    if hz <= 0:
        return open_range[0] if open_range else ch.default
    strobe = ch.value_for("ShutterStrobe", "Strobe") or ch.value_for("StrobeSpeed")
    if not strobe:
        return open_range[0] if open_range else ch.default
    lo, hi = strobe
    rng = next((r for r in ch.ranges if r.lo == lo and r.kind in ("ShutterStrobe", "StrobeSpeed")), None)
    a, b = (hz_of(rng.start), hz_of(rng.end)) if rng else (None, None)
    if a is not None and b is not None and a != b:     # the profile states real speeds
        t = _clamp((hz - a) / (b - a))
        return int(round(lo + t * (hi - lo)))
    if rng and rng.start.lower() == "fast" and rng.end.lower() == "slow":
        return int(round(hi - _clamp((hz - 1) / 19) * (hi - lo)))
    # Unknown speed curve: map 1..20 Hz linearly across the strobe range. The
    # range comment says which end is fast.
    comment = next((r.detail for r in ch.ranges if r.lo == lo), "").lower()
    t = _clamp((hz - 1) / 19)
    fast_first = "fast to slow" in comment
    if fast_first:
        t = 1 - t
    return int(round(lo + t * (hi - lo)))
