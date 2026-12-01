# SPDX-License-Identifier: GPL-3.0-or-later
"""Running DMX lasers, carefully.

Beatwash never aims or draws with a laser. Most club lasers have a mode channel with an
"off" range and a "sound active" range, where the laser runs its own built-in show to
its microphone. Beatwash only switches that channel between the two: on during drops
once someone has armed lasers and confirmed they are mounted above head height, off
otherwise. Every other channel stays at 0.

A laser whose profile has no recognisable off and sound ranges is never switched on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .fixtures import Mode

_SOUND = re.compile(r"sound", re.I)
_OFF = re.compile(r"\boff\b|blackout|shut ?off", re.I)
_MODE_NAME = re.compile(r"mode|control|program|show|setting|operat", re.I)


@dataclass
class LaserControl:
    index: int          # channel index within the mode
    channel: str
    off: int            # DMX value that turns the laser off
    on: int             # DMX value for its sound-active show
    detail: str


def _text(r) -> str:
    return f"{r.detail} {r.comment}"


def laser_control(mode: Mode) -> Optional[LaserControl]:
    """The channel and values that switch this laser between off and sound-active."""
    found = []
    for i, ch in enumerate(mode.channels):
        sound = [r for r in ch.ranges if _SOUND.search(_text(r)) and not _OFF.search(_text(r))]
        off = [r for r in ch.ranges if _OFF.search(_text(r)) and not _SOUND.search(_text(r))]
        if sound and off:
            s = sound[0]
            found.append(LaserControl(i, ch.key, off[0].lo, (s.lo + s.hi) // 2, _text(s).strip()))
    if not found:
        return None
    named = [c for c in found if _MODE_NAME.search(c.channel)]
    return (named or found)[0]


def laser_values(mode: Mode, on: bool) -> bytes:
    out = bytearray(mode.footprint)
    ctl = laser_control(mode)
    if ctl is not None:
        out[ctl.index] = ctl.on if on else ctl.off
    return bytes(out)
