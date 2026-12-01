# SPDX-License-Identifier: GPL-3.0-or-later
"""Spatial pixel effects. Brightness stays downstream of the ordinary strobe gates."""

from __future__ import annotations

import colorsys
import math

from .effects import Ctx, Layer, effect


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


def apply_pixel_look(out, points, ctx, section, intensity, progress, override):
    # A collection of ordinary fixtures keeps the original scene exactly as it was.
    if not points or not any(index > 0 for _, index, _, _ in points):
        return
    low, high = points[0][2], points[-1][2]
    xs = [(p[2] - low) / (high - low) if high > low else 0.5 for p in points]
    pixel_ctx = Ctx(len(xs), xs, [], ctx.music, ctx.palette, ctx.seed, ctx.beat0)
    choices = {"build": ("pixel_fill",), "drop": ("pixel_chase", "pixel_sparkle", "pixel_rainbow"),
               "intro": ("pixel_wave", "pixel_split"), "break": ("pixel_wave", "pixel_split"),
               "outro": ("pixel_wave",), "groove": ("pixel_wave", "pixel_vu", "pixel_split", "pixel_rainbow")}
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
