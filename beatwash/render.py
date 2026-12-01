"""Turn per-fixture light states into DMX channel values."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional

from .fixtures import Mode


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

    def copy(self) -> "LightState":
        return LightState(self.intensity, tuple(self.color), self.white, self.amber, self.uv,
                          self.strobe_hz, self.pan, self.tilt, self.fog, dict(self.extra))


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
    if pull_white and mode.has("white"):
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
    for i, ch in enumerate(mode.channels):
        role = ch.role
        if role == "intensity":
            out[i] = _byte(level)
        elif role in colors:
            v = colors[role]
            if role in ("cyan", "magenta", "yellow"):
                v = 1 - (1 - v) * scale
            else:
                v = v * scale
            out[i] = _byte(v)
        elif role == "strobe":
            out[i] = _strobe_value(ch, s.strobe_hz)
        elif role == "pan":
            out[i] = _byte(s.pan)
        elif role == "tilt":
            out[i] = _byte(s.tilt)
        elif role == "fog":
            out[i] = _byte(s.fog)
        elif ch.key in s.extra:
            out[i] = _byte(s.extra[ch.key])
        else:
            out[i] = ch.default
    return bytes(out)


def _strobe_value(ch, hz: float) -> int:
    open_range = ch.value_for("ShutterStrobe", "Open")
    if hz <= 0:
        return open_range[0] if open_range else ch.default
    strobe = ch.value_for("ShutterStrobe", "Strobe")
    if not strobe:
        return open_range[0] if open_range else ch.default
    lo, hi = strobe
    # Unknown speed curve: map 1..20 Hz linearly across the strobe range. The
    # range comment says which end is fast.
    comment = next((r.detail for r in ch.ranges if r.lo == lo), "").lower()
    t = _clamp((hz - 1) / 19)
    fast_first = "fast to slow" in comment
    if fast_first:
        t = 1 - t
    return int(round(lo + t * (hi - lo)))
