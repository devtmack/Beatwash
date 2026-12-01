# SPDX-License-Identifier: GPL-3.0-or-later
"""Spatial pixel effects. Brightness stays downstream of the ordinary strobe gates.

Also five effects ported from QLC+'s RGB scripts (ripple, meteor, twinkle, fire, aurora):
see "QLC+ ports" below. They run as ordinary level and colour layers (the effect editor's
base types and built-in recipes) and as pixel looks.
"""

from __future__ import annotations

import colorsys
import math
from typing import List, Tuple

from ..safety import MAX_FLASH_HZ
from .effects import RGB, Ctx, Layer, effect, hex_rgb, order_along


def stage_pixels(patch, library):
    """Ordered (fixture ID, pixel index, X, Z) in room metres."""
    points = []
    width, depth = patch.stage["width"], patch.stage["depth"]
    for fixture in patch.ordered():
        try:
            profile = library.get(fixture.profile)
            mode = profile.mode(fixture.mode)
        except KeyError:
            continue
        if profile.hazard:
            continue
        size = profile.shape().get("size_mm")
        span = size[0] / 1000 if size and size[0] > 0 else 1.0 if profile.kind == "bar" else 0.45
        side = size[2] / 1000 if size and size[2] > 0 else 0.32
        angle = math.radians(fixture.aim_pan)
        c, s = math.cos(angle), math.sin(angle)
        x, z = fixture.x * width, (1.0 - fixture.y) * depth
        for index, pixel in enumerate(mode.pixels):
            dx, _, dz = pixel.offset
            dx, dz = dx * span, dz * side
            points.append((fixture.id, index, x + c * dx - s * dz, z + s * dx + c * dz))
    return sorted(points, key=lambda p: (p[2], p[3], p[0], p[1]))


def _palette(ctx, i=0):
    return ctx.palette[i % len(ctx.palette)]


def _coordinates(ctx, direction):
    if direction == "right_to_left":
        return [1 - x for x in ctx.xs]
    if direction == "center_out":
        return [abs(x - 0.5) * 2 for x in ctx.xs]
    return ctx.xs


@effect("pixel_wave", "Pixel sweep", "pixel", "A soft wave travels across the rig's pixels.", direction="left_to_right")
def wave(ctx, params):
    return [(_palette(ctx), 0.35 + 0.65 * (0.5 + 0.5 * math.cos(math.tau * (x - ctx.scene_beat / 8))))
            for x in _coordinates(ctx, params["direction"])]


@effect("pixel_chase", "Pixel chase", "pixel", "A smooth highlight chases across physical pixels.")
def chase(ctx, params):
    phase = (ctx.scene_beat / 8) % 1
    return [(_palette(ctx, 1), 0.25 + 0.75 * (0.5 + 0.5 * math.cos(math.tau * (x - phase))) ** 4)
            for x in ctx.xs]


@effect("pixel_vu", "Pixel VU", "pixel", "The live audio level lights a soft meter across the rig.")
def vu(ctx, params):
    energy = ctx.music.energy
    return [(_palette(ctx, int(3 * x)), 0.2 + 0.8 * max(0.0, min(1.0, (energy - x) * 6 + 0.5)))
            for x in ctx.xs]


@effect("pixel_sparkle", "Pixel sparkle", "pixel", "Individual pixels brighten with a slow, seeded shimmer.")
def sparkle(ctx, params):
    rng = ctx.rng(421)
    return [(_palette(ctx, i), 0.42 + 0.58 * (0.5 + 0.5 * math.sin(ctx.beat * 1.3 + rng.random() * math.tau)) ** 4)
            for i in range(ctx.n)]


@effect("pixel_rainbow", "Pixel rainbow", "pixel", "A continuously scrolling color gradient across the rig.")
def rainbow(ctx, params):
    return [(colorsys.hsv_to_rgb((x + ctx.scene_beat / 24) % 1, 0.78, 1.0), 0.85) for x in ctx.xs]


@effect("pixel_split", "Pixel split", "pixel", "Alternating pixels take two colors from the current look.")
def split(ctx, params):
    return [(_palette(ctx, i % 2), 0.82) for i in range(ctx.n)]


@effect("pixel_fill", "Pixel build fill", "pixel", "The rig gradually fills as a build approaches the drop.", progress=0.0)
def fill(ctx, params):
    return [(_palette(ctx, 1), 0.2 + 0.8 * max(0.0, min(1.0, (params["progress"] - x) * 8 + 0.5)))
            for x in ctx.xs]


# ============================================================================ QLC+ ports
# Ported from QLC+'s RGB scripts (resources/rgbscripts in github.com/mcallegari/qlcplus,
# Apache-2.0, text in beatwash/catalog/LICENSE-QLCPLUS.txt), all by Branson Matheson.
# Modified for Beatwash: the JavaScript drew one frame at a time on a 2D pixel grid with
# random spawns and per-frame fading. Here only the maths is kept, rewritten in Python on
# the fixtures' stage positions (x across, y front to back) as a pure function of the beat
# and the scene's seed, so the same beat always gives the same light. The grid plumbing,
# the properties and the extra modes are left out. Each effect's original header is kept
# above it.
#
# None of them strobes: each one moves no faster than one swing per ``speed`` beats and
# never faster than SOFT_HZ, a quarter of the strobe cap. They only make colours and levels.

SOFT_HZ = MAX_FLASH_HZ / 4


def _soft(ctx: Ctx, beats: float) -> float:
    """``beats``, slowed so one cycle never comes faster than SOFT_HZ at this tempo."""
    return max(beats, ctx.music.bpm / 60.0 / SOFT_HZ, 1e-3)


def _ys(ctx: Ctx) -> List[float]:
    return list(ctx.ys) if ctx.ys and len(ctx.ys) == ctx.n else [0.5] * ctx.n


def _hash01(i: int, salt: int, seed: int) -> float:
    """twinklefox.js's per-pixel hash: the same inputs always give the same 0..1."""
    h = (i * 374761393 + (seed & 0xFFFF) * 668265263 + salt * 2246822519) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 1274126177) & 0xFFFFFFFF
    h ^= h >> 16
    return h / 4294967296


def _lerp_color(a: RGB, b: RGB, t: float) -> RGB:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _sample(pal, t: float) -> RGB:
    """A colour ``t`` (0..1) of the way through a list of colours, blended."""
    if len(pal) == 1:
        return pal[0]
    x = max(0.0, min(1.0, t)) * (len(pal) - 1)
    i = min(int(x), len(pal) - 2)
    return _lerp_color(pal[i], pal[i + 1], x - i)


# ---------------------------------------------------------------------------- ripple
# /*
#   Q Light Controller Plus
#   ripple.js
#
#   Expanding ripple circles from random centers
#   Ported from FastLED-style idea to QLC+ RGBScript
#
#   Copyright (c) Branson Matheson
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0.txt
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
# */
# Modified: one ring is born every ``beats`` at a point on the stage set by the direction
# (centre, left or right edge; "outside in" closes rings onto the centre) instead of at
# random cells; ring brightness falls with age instead of a per-frame map fade.
RIPPLE_STEP = 0.3          # stage widths a ring grows between births
RIPPLE_REACH = 1.2         # rings fade out by here (past the far corner)
_RIPPLE_FROM = {"left_to_right": (0.0, 0.5), "right_to_left": (1.0, 0.5)}


def ripple_levels(ctx: Ctx, pattern: str, beats: float, width: float, fade: float) -> List[float]:
    cx, cy = _RIPPLE_FROM.get(pattern, (0.5, 0.5))
    t = ctx.scene_beat / _soft(ctx, beats)
    born, into = math.floor(t), t - math.floor(t)
    thick = 0.04 + 0.2 * width
    rings = int(RIPPLE_REACH / RIPPLE_STEP) + 1
    out = []
    for x, y in zip(ctx.xs, _ys(ctx)):
        d = math.hypot(x - cx, y - cy)
        if pattern == "outside_in":
            d = RIPPLE_REACH - d
        v = 0.0
        for j in range(rings):
            if born - j < 0:
                break                                    # not born yet in this scene
            age = into + j
            tri = 1 - abs(d - age * RIPPLE_STEP) / thick   # peaks on the ring's line
            if tri > 0:
                v += tri * math.exp(-2.0 * fade * age)
        out.append(min(1.0, v))
    return out


@effect("ripple", "Ripple", "level", "Rings spread out from a point on the stage",
        pattern="center_out", beats=2.0, width=0.35, fade=0.5, floor=0.0)
def ripple(ctx, p):
    lo = p["floor"]
    return [lo + (1 - lo) * v for v in ripple_levels(ctx, p["pattern"], p["beats"], p["width"], p["fade"])]


# ---------------------------------------------------------------------------- meteor
# /*
#   Q Light Controller Plus
#   meteor.js
#
#   FastLED-inspired "Meteor Rain" (falling meteors with tails)
#   Ported to QLC+ RGBScript by Branson Matheson
#
#   Copyright (c) Branson Matheson
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0.txt
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
# */
# Modified: METEORS meteors cross the rig along the direction, one setting off every
# ``beats`` (each crossing takes METEORS times as long), each pass with its own seeded
# brightness; the tail keeps the script's straight-line fade, added up and capped at full.
METEORS = 3


def meteor_levels(ctx: Ctx, pattern: str, beats: float, tail: float) -> List[float]:
    length = 0.1 + 0.9 * tail                       # tail, in rig widths
    span = 1.0 + length + 0.05
    t = ctx.scene_beat / (_soft(ctx, beats) * METEORS)
    heads = []
    for k in range(METEORS):
        cyc = t + k / METEORS
        n = math.floor(cyc)
        heads.append(((cyc - n) * span - 0.05, 0.6 + 0.4 * _hash01(n, k, ctx.seed)))
    out = []
    for u in order_along(ctx, pattern):
        v = 0.0
        for head, bright in heads:
            behind = head - u
            if -0.05 < behind < 0:
                v += bright * (1 + behind / 0.05)            # soft leading edge
            elif 0 <= behind <= length:
                v += bright * (1 - behind / (length * 1.05))  # meteor.js's straight fade
        out.append(min(1.0, v))
    return out


@effect("meteor", "Meteor", "level", "Meteors cross the rig, each with a fading tail",
        pattern="left_to_right", beats=1.0, tail=0.4, floor=0.0)
def meteor(ctx, p):
    lo = p["floor"]
    return [lo + (1 - lo) * v for v in meteor_levels(ctx, p["pattern"], p["beats"], p["tail"])]


# ---------------------------------------------------------------------------- twinkle
# /*
#   Q Light Controller Plus
#   twinklefox.js
#
#   FastLED "TwinkleFox" style twinkles with palettes, attack/decay and optional
#   incandescent warming on the fade. Ported to QLC+ RGBScript.
#
#   Controls
#   - Speed (1..10): overall animation rate (attack/decay progression)
#   - Density (0..10): how many twinkles spawn over time
#   - Background (% 0..40): dim background level under twinkles
#   - Palette: set of curated palettes; or provide custom colors (API v3)
#   - Incandescent Warmth (% 0..100): warms the color as it fades (tail becomes amber)
#
#   API: v3 (acceptColors) — if custom colors are provided, they override the selected palette
#
#   Copyright (c) Branson Matheson
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0.txt
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
# */
# Modified: timed in beats instead of frames, hashed per fixture and per scene seed; a
# glint lasts at least a beat. Its colour comes from the layer's colours (the palettes,
# background and warmth controls are left out).
def _attack_decay(phase: float) -> float:
    """twinklefox.js's fast rise and slow fall over one glint, 0..1."""
    a = 0.18
    if phase < a:
        return max(0.0, phase / a)
    return max(0.0, min(1.0, 1 - ((phase - a) / (1 - a)) ** 1.9))


def twinkle_levels(ctx: Ctx, beats: float, density: float) -> List[float]:
    active = max(1.0, 2.0 * _soft(ctx, beats))       # beats one glint takes
    gap = active * (0.5 + 8.0 * (1.0 - max(0.0, min(1.0, density))))
    out = []
    for i in range(ctx.n):
        period = active + gap * (0.5 + _hash01(i, 7, ctx.seed))
        pos = (ctx.scene_beat + _hash01(i, 11, ctx.seed) * period) % period
        out.append(_attack_decay(pos / active) if pos < active else 0.0)
    return out


@effect("twinkle", "Twinkle", "level", "Soft random glints", beats=1.0, density=0.35, floor=0.0)
def twinkle(ctx, p):
    lo = p["floor"]
    return [lo + (1 - lo) * v for v in twinkle_levels(ctx, p["beats"], p["density"])]


# ---------------------------------------------------------------------------- fire
# /*
#   Q Light Controller Plus
#   fire.js
#
#   FastLED-inspired "Fire/Heat" effect with options:
#   - Orientation (Bottom->Top or Top->Bottom)
#   - Flame types: Standard (smooth), Cartoon (banded)
#   - Speed (simulation iterations per frame)
#   - Fire Width (%), Fire Height (%)
#   - Width Concentration (%): distribution across Fire Width (lower = more concentrated, less fire at edges)
#   - Coals vs Flames percentage (blend)
#   - Coals: plasma-like layer with user colors and config
#
#   Licensed under the Apache License, Version 2.0
# */
# Author (per the script): Branson Matheson with help from Augment.
# Modified: the "Standard" flame only. The rig is a slice through the flame: across the
# stage is across the flame and front to back is base to tip. The flame's wandering
# centre line, its bulges, flicker and rise and the heat-to-colour ramp are the script's;
# the warp plumes, cartoon flames and tunnel modes are left out. Time runs in beats, the
# per-column random phases come from the scene's seed, and the coals are a low glow under
# the flame. With your own colours, heat runs through them from coolest to hottest.
def fire_heat(ctx: Ctx, beats: float, width: float) -> List[float]:
    """Heat 0..1 per fixture."""
    phase = math.tau * ctx.scene_beat / (_soft(ctx, beats) * 5.5)   # flicker: one swing per ``beats``
    eff = 0.3 + 0.7 * max(0.0, min(1.0, width))       # how much of the rig is flame
    p1, p2 = math.tau * _hash01(0, 1, ctx.seed), math.tau * _hash01(0, 2, ctx.seed)
    out = []
    for i, (x, y) in enumerate(zip(order_along(ctx, "left_to_right"), _ys(ctx))):
        yn = max(0.0, min(1.0, y))
        taper = 1.0 - yn
        und = 0.6 * math.sin(3.4 * yn - 0.9 * phase + p1) + 0.4 * math.sin(2.1 * yn - 0.7 * phase - p2)
        sway = 0.15 * eff * taper * math.sin(3.0 * yn - 0.8 * phase + p2 * 0.5)
        cx = 0.5 + und * 0.6 * eff * taper * (0.85 + 0.3 * _hash01(i, 3, ctx.seed)) * 0.5 + sway
        rad = eff * (0.15 + 0.2 * taper ** 0.8)
        rad *= 1 + 0.25 * math.exp(-0.5 * ((yn - 0.18) / 0.12) ** 2) + 0.18 * math.exp(-0.5 * ((yn - 0.6) / 0.1) ** 2)
        rad *= 1 + 0.12 * math.sin(4.2 * yn - 1.6 * phase + p1 * 0.6)
        rad = max(0.05, rad + 0.1 * eff * taper * math.sin(-1.9 * phase + yn * 0.35 + x * 0.11 + p2 * 0.3))
        d = abs(x - cx)
        flame = 0.0
        if d <= rad:
            core = (1 - d / rad) ** 1.2
            flicker = 0.8 + 0.2 * math.sin(-5.5 * phase + yn * 0.7 + x * 0.13 + p1 * 0.7)
            rise = 0.9 + 0.1 * math.sin(6.0 * yn - 3.0 * phase)
            flame = core * (0.7 + 0.3 * taper) * flicker * rise
        coals = 0.18 + 0.1 * (0.5 + 0.5 * math.sin(math.tau * x * 1.3 + phase) * math.cos(math.tau * yn * 1.2))
        out.append(max(flame, coals))
    return out


def heat_color(heat: float) -> Tuple[RGB, float]:
    """fire.js's heatToColorStandard: dark red, orange, yellow, white tips. As (hue at full
    brightness, brightness)."""
    t = int(max(0.0, min(1.0, heat)) * 255)
    if t < 24:
        return (1.0, 0.0, 0.0), 0.0
    tt = int(((t / 255) ** 1.6) * 255)
    if tt < 96:
        r, g, b = min(255, int(40 + tt * 1.9)), tt, 0
    elif tt < 192:
        r, g, b = 255, min(255, int(110 + (tt - 96) * 1.5)), 0
    else:
        r, g, b = 255, 255, min(255, (tt - 192) * 2)
    top = max(r, g, b)
    return (r / top, g / top, b / top), top / 255


@effect("fire", "Fire", "level", "Flickering flame, brightest in the middle", beats=1.0, width=0.6, floor=0.0)
def fire(ctx, p):
    lo = p["floor"]
    return [lo + (1 - lo) * heat_color(h)[1] for h in fire_heat(ctx, p["beats"], p["width"])]


@effect("fire_color", "Fire colours", "color", "Flame colours from the fire's heat", beats=1.0, width=0.6, colors=())
def fire_color(ctx, p):
    heats = fire_heat(ctx, p["beats"], p["width"])
    if p["colors"]:
        pal = [hex_rgb(h) for h in p["colors"]]
        return [_sample(pal, h) for h in heats]
    return [heat_color(h)[0] for h in heats]


# ---------------------------------------------------------------------------- aurora
# /*
#   Q Light Controller Plus
#   aurora.js
#
#   Slow flowing noise bands with cool palettes (Aurora)
#   Ported to QLC+ RGBScript
#
#   Licensed under the Apache License, Version 2.0
# */
# Author (per the script): Branson Matheson with help from Augment.
# Modified: the noise and contrast are the script's, sampled at each fixture's stage
# position with time in beats; colours come from the look or the layer's own list (its
# default palette is left out), and brightness follows the band, with the script's
# gentle fade towards the front and back.
_PERM = [151, 160, 137, 91, 90, 15, 131, 13, 201, 95, 96, 53, 194, 233, 7, 225, 140, 36, 103, 30, 69, 142,
         8, 99, 37, 240, 21, 10, 23, 190, 6, 148, 247, 120, 234, 75, 0, 26, 197, 62, 94, 252, 219, 203, 117, 35, 11, 32,
         57, 177, 33, 88, 237, 149, 56, 87, 174, 20, 125, 136, 171, 168, 68, 175, 74, 165, 71, 134, 139, 48, 27, 166,
         77, 146, 158, 231, 83, 111, 229, 122, 60, 211, 133, 230, 220, 105, 92, 41, 55, 46, 245, 40, 244, 102, 143, 54,
         65, 25, 63, 161, 1, 216, 80, 73, 209, 76, 132, 187, 208, 89, 18, 169, 200, 196, 135, 130, 116, 188, 159, 86,
         164, 100, 109, 198, 173, 186, 3, 64, 52, 217, 226, 250, 124, 123, 5, 202, 38, 147, 118, 126, 255, 82, 85, 212,
         207, 206, 59, 227, 47, 16, 58, 17, 182, 189, 28, 42, 223, 183, 170, 213, 119, 248, 152, 2, 44, 154, 163, 70,
         221, 153, 101, 155, 167, 43, 172, 9, 129, 22, 39, 253, 19, 98, 108, 110, 79, 113, 224, 232, 178, 185, 112, 104,
         218, 246, 97, 228, 251, 34, 242, 193, 238, 210, 144, 12, 191, 179, 162, 241, 81, 51, 145, 235, 249, 14, 239,
         107, 49, 192, 214, 31, 181, 199, 106, 157, 184, 84, 204, 176, 115, 121, 50, 45, 127, 4, 150, 254, 138, 236,
         205, 93, 222, 114, 67, 29, 24, 72, 243, 141, 128, 195, 78, 66, 215, 61, 156, 180] * 2


def _fade(t: float) -> float:
    return t * t * t * (t * (t * 6 - 15) + 10)


def _grad(h: int, x: float, y: float, z: float) -> float:
    h &= 15
    u = x if h < 8 else y
    v = y if h < 4 else (x if h in (12, 14) else z)
    return (-u if h & 1 else u) + (-v if h & 2 else v)


def noise3(x: float, y: float, z: float) -> float:
    """aurora.js's Perlin noise, -1..1."""
    fx, fy, fz = math.floor(x), math.floor(y), math.floor(z)
    X, Y, Z = int(fx) & 255, int(fy) & 255, int(fz) & 255
    x, y, z = x - fx, y - fy, z - fz
    u, v, w = _fade(x), _fade(y), _fade(z)
    P = _PERM
    A = P[X] + Y
    AA, AB = P[A] + Z, P[A + 1] + Z
    B = P[X + 1] + Y
    BA, BB = P[B] + Z, P[B + 1] + Z

    def lerp(a, b, t):
        return a + t * (b - a)
    return lerp(lerp(lerp(_grad(P[AA], x, y, z), _grad(P[BA], x - 1, y, z), u),
                     lerp(_grad(P[AB], x, y - 1, z), _grad(P[BB], x - 1, y - 1, z), u), v),
                lerp(lerp(_grad(P[AA + 1], x, y, z - 1), _grad(P[BA + 1], x - 1, y, z - 1), u),
                     lerp(_grad(P[AB + 1], x, y - 1, z - 1), _grad(P[BB + 1], x - 1, y - 1, z - 1), u), v), w)


def aurora_bands(ctx: Ctx, beats: float, width: float) -> List[Tuple[float, float]]:
    """(band 0..1, edge fade) per fixture."""
    t = ctx.scene_beat / _soft(ctx, beats)
    sc = 0.6 + 2.4 * max(0.0, min(1.0, width))       # more bands across the rig as width rises
    off = 17.0 * _hash01(0, 5, ctx.seed)              # each scene drifts through other bands
    out = []
    for x, y in zip(ctx.xs, _ys(ctx)):
        v = noise3(x * sc * 0.8 + off, y * sc * 0.8 + t * 0.7, t * 0.2)
        v = 0.5 + ((v + 1) / 2 - 0.5) * (1 + 2 * 0.8)   # the script's contrast at 80
        out.append((max(0.0, min(1.0, v)), 1 - 0.25 * abs(y - 0.5) * 2))
    return out


@effect("aurora", "Aurora", "level", "Slow bands of light drift over the rig", beats=8.0, width=0.4, floor=0.0)
def aurora(ctx, p):
    lo = p["floor"]
    return [lo + (1 - lo) * edge * (0.35 + 0.65 * v) for v, edge in aurora_bands(ctx, p["beats"], p["width"])]


@effect("aurora_color", "Aurora colours", "color", "Colours drift in slow bands", beats=8.0, width=0.4, colors=())
def aurora_color(ctx, p):
    pal = [hex_rgb(h) for h in p["colors"]] or ctx.palette
    return [_sample(pal, v) for v, _ in aurora_bands(ctx, p["beats"], p["width"])]


# ---------------------------------------------------------------------------- as pixel looks
@effect("pixel_ripple", "Pixel ripple", "pixel", "Rings spread out across the rig's pixels.", direction="center_out")
def pixel_ripple(ctx, params):
    return [(_palette(ctx, 1), 0.3 + 0.7 * v) for v in ripple_levels(ctx, params["direction"], 2.0, 0.35, 0.5)]


@effect("pixel_meteor", "Pixel meteor", "pixel", "Meteors with fading tails cross the pixels.", direction="left_to_right")
def pixel_meteor(ctx, params):
    return [(_palette(ctx), 0.2 + 0.8 * v) for v in meteor_levels(ctx, params["direction"], 1.0, 0.4)]


@effect("pixel_twinkle", "Pixel twinkle", "pixel", "Soft glints across the pixels in the look's colours.")
def pixel_twinkle(ctx, params):
    return [(_palette(ctx, int(_hash01(i, 13, ctx.seed) * len(ctx.palette))), 0.35 + 0.65 * v)
            for i, v in enumerate(twinkle_levels(ctx, 1.0, 0.35))]


@effect("pixel_fire", "Pixel fire", "pixel", "A flickering flame across the pixels.")
def pixel_fire(ctx, params):
    return [(c, 0.3 + 0.7 * lv) for c, lv in (heat_color(h) for h in fire_heat(ctx, 1.0, 0.6))]


@effect("pixel_aurora", "Pixel aurora", "pixel", "The look's colours drift in slow bands.")
def pixel_aurora(ctx, params):
    return [(_sample(ctx.palette, v), 0.4 + 0.6 * v * edge) for v, edge in aurora_bands(ctx, 8.0, 0.4)]


def apply_pixel_look(out, points, ctx, section, intensity, progress, override):
    # A collection of ordinary fixtures keeps the original scene exactly as it was.
    if not points or not any(index > 0 for _, index, _, _ in points):
        return
    low, high = points[0][2], points[-1][2]
    xs = [(p[2] - low) / (high - low) if high > low else 0.5 for p in points]
    front, back = min(p[3] for p in points), max(p[3] for p in points)
    ys = [(p[3] - front) / (back - front) if back - front > 0.05 else 0.0 for p in points]
    pixel_ctx = Ctx(len(xs), xs, [], ctx.music, ctx.palette, ctx.seed, ctx.beat0, ys=ys)
    choices = {"build": ("pixel_fill", "pixel_meteor"),
               "drop": ("pixel_chase", "pixel_sparkle", "pixel_rainbow", "pixel_ripple"),
               "intro": ("pixel_wave", "pixel_split", "pixel_aurora"),
               "break": ("pixel_wave", "pixel_split", "pixel_fire", "pixel_aurora"),
               "outro": ("pixel_wave",),
               "groove": ("pixel_wave", "pixel_vu", "pixel_split", "pixel_rainbow", "pixel_twinkle")}
    options = choices.get(section, ())
    if not options:
        return
    if intensity < 0.4 and section == "drop":
        options = ("pixel_wave", "pixel_split")
    key = options[ctx.seed % len(options)]
    direction = ("left_to_right", "right_to_left", "center_out")[(ctx.seed // 4) % 3]
    values = Layer(key, {"progress": progress, "direction": direction}).run(pixel_ctx)
    grouped = {}
    for (fid, index, _, _), (color, level) in zip(points, values):
        if fid in out:
            grouped.setdefault(fid, {})[index] = (color, level)
    for fid, mapping in grouped.items():
        state = out[fid]
        strength = 0.55 + 0.35 * intensity
        cells = []
        for index in range(len(mapping)):
            color, gain = mapping[index]
            color = state.color if override else tuple(a + (b - a) * strength for a, b in zip(state.color, color))
            cells.append((color, 1.0 + (gain - 1.0) * strength))
        if len(cells) == 1:
            state.color, gain = cells[0]
            state.intensity *= gain
        else:
            state.pixels = tuple(cells)
