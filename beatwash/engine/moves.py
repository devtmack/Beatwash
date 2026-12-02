# SPDX-License-Identifier: GPL-3.0-or-later
"""Movement shapes for moving heads: where a head's beam goes over one cycle.

Each shape gives an offset (-1..1 across, -1..1 up and down) at angle ``t`` (radians, one
cycle every 2*pi). The engine scales that by the section's pan and tilt size, adds it to
straight ahead, and keeps tilt above the floor that keeps beams out of the crowd's eyes.

The four older shapes (circle, figure 8, sweep, fan) offset each head by its place across
the stage. The newer ones (Lissajous, diamond, square, leaf) use a phase spread instead:
head ``i`` of ``n`` runs ``spread * i / n`` of a cycle ahead, so a row of heads fans one
shape out across the room, and one head alone runs it unshifted. The maths here is
Beatwash's own, after the idea behind QLC+ EFX.
"""

from __future__ import annotations

import math
from typing import Tuple

# Names the effect editor offers, in its order; "" follows the music.
SHAPES = {"circle": "Circle", "figure8": "Figure 8", "sweep": "Sweep", "fan": "Fan",
          "lissajous": "Lissajous", "diamond": "Diamond", "square": "Square", "leaf": "Leaf"}
SPREAD_SHAPES = ("lissajous", "diamond", "square", "leaf")
PREFIX = "shape:"                     # an effect's movers value that picks a shape, not a place
SPREAD = 0.5                          # half a cycle between the first and last head
LISSAJOUS = (3, 2, math.pi / 2)       # x frequency, y frequency, x phase


def shape_of(movers: str) -> str:
    """The shape an effect's movers value asks for, or ""."""
    if movers.startswith(PREFIX) and movers[len(PREFIX):] in SHAPES:
        return movers[len(PREFIX):]
    return ""


def phase(i: int, n: int, spread: float = SPREAD) -> float:
    """How far (radians) head ``i`` of ``n`` runs ahead of the first."""
    return 2 * math.pi * spread * i / n if n > 1 else 0.0


def _polygon(t: float, corners) -> Tuple[float, float]:
    """Walk round ``corners`` at an even pace, one lap per cycle."""
    u = (t / (2 * math.pi)) % 1.0 * len(corners)
    k = int(u) % len(corners)
    f = u - int(u)
    (x0, y0), (x1, y1) = corners[k], corners[(k + 1) % len(corners)]
    return x0 + (x1 - x0) * f, y0 + (y1 - y0) * f


DIAMOND = ((0.0, 1.0), (1.0, 0.0), (0.0, -1.0), (-1.0, 0.0))
SQUARE = ((-1.0, 1.0), (1.0, 1.0), (1.0, -1.0), (-1.0, -1.0))


def offset(shape: str, t: float) -> Tuple[float, float]:
    """(across, up) in -1..1 for a phase-spread shape at angle ``t``."""
    if shape == "lissajous":
        a, b, d = LISSAJOUS
        return math.sin(a * t + d), math.sin(b * t)
    if shape == "diamond":
        return _polygon(t, DIAMOND)
    if shape == "square":
        return _polygon(t, SQUARE)
    if shape == "leaf":         # a four-leaf rose: r = cos(2t), each leaf out and back to the middle
        r = math.cos(2 * t)
        return r * math.cos(t), r * math.sin(t)
    raise ValueError(f"Not a phase-spread shape: {shape}")
