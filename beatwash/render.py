# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn per-fixture light states into DMX channel values."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Optional

from .fixtures import LASER_KEY, STROBE_PANEL_KEY, Channel, Mode, hz_of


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

    def copy(self) -> "LightState":
        return LightState(self.intensity, tuple(self.color), self.white, self.amber, self.uv,
                          self.strobe_hz, self.pan, self.tilt, self.fog, dict(self.extra), self.pixels)


BLACK = LightState(intensity=0.0, color=(0.0, 0.0, 0.0))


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
        s = LightState(0.0, (0.0, 0.0, 0.0), 0.0, 0.0, 0.0, 0.0, s.pan, s.tilt, s.fog, s.extra)
    w = _clamp(s.white)
    # A strobe panel's white channel isn't the fixture's white emitter (GigBAR-style bars).
    if pull_white and any(c.role == "white" and not STROBE_PANEL_KEY.search(c.key) and not LASER_KEY.search(c.key)
                          for c in mode.channels):
        common = min(r, g, b)
        r, g, b = r - common, g - common, b - common
        w = _clamp(w + common)
    has_master = mode.has("intensity")
    level = _clamp(s.intensity)
    scale = 1.0 if has_master else level
    colors = {"red": r, "green": g, "blue": b, "white": w,
              "amber": _clamp(s.amber), "uv": _clamp(s.uv),
              # subtractive mixing for CMY fixtures
              "cyan": 1 - r, "magenta": 1 - g, "yellow": 1 - b, "lime": 0.0}
    out = bytearray(mode.footprint)
    fine: dict = {}    # coarse channel key -> 16-bit value, for its fine channel
    has_fine = {c.fine_of for c in mode.channels if c.fine_of}
    mixes = any(mode.has(c) for c in ("red", "green", "blue", "cyan", "magenta", "yellow"))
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
            out[i] = ch.default if mixes else _wheel_value(ch, (r, g, b), w)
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
        elif ch.key in s.extra:
            out[i] = _byte(s.extra[ch.key])
        else:
            out[i] = ch.default
    for i, ch in enumerate(mode.channels):
        if ch.role.endswith("_fine") and ch.fine_of in fine:
            out[i] = fine[ch.fine_of] & 0xFF
    if len(mode.pixels) > 1:
        _render_pixels(mode, s, out, pull_white)
    if len(mode.pixels) > 1 or any(LASER_KEY.search(c.key) for c in mode.channels):
        _render_parts(mode, s, out)
    return bytes(out)


def _off_value(ch) -> int:
    off = next((r for r in ch.ranges if r.kind == "NoFunction" or
                re.search(r"\boff\b|blackout|no strobe|stop", f"{r.detail} {r.comment}", re.I)), None)
    return off.lo if off else 0


def _render_parts(mode: Mode, s: LightState, out: bytearray) -> None:
    """Multi-part fixtures (GigBAR-style bars): a built-in laser is always held off, and a
    strobe panel lights only with the white (or UV) in the look, at the fixture's level."""
    level = _clamp(s.intensity)
    white = _clamp(_clamp(s.white) + min(_clamp(c) for c in s.color)) if level > 0 else 0.0
    for i, ch in enumerate(mode.channels):
        if LASER_KEY.search(ch.key):
            out[i] = _off_value(ch)
        elif STROBE_PANEL_KEY.search(ch.key) and ch.role in ("intensity", "white", "uv"):
            v = _clamp(s.uv) if re.search(r"\buv\b", ch.key, re.I) else white
            out[i] = _byte(v * level)


def _render_pixels(mode, state, out, pull_white):
    local_dimmers = {p.slots["intensity"] for p in mode.pixels if "intensity" in p.slots}
    global_dimmer = any(ch.role == "intensity" and i not in local_dimmers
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
    strobe = ch.value_for("ShutterStrobe", "Strobe")
    if not strobe:
        return open_range[0] if open_range else ch.default
    lo, hi = strobe
    rng = next((r for r in ch.ranges if r.lo == lo and r.kind == "ShutterStrobe"), None)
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
