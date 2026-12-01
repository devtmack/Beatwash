# SPDX-License-Identifier: GPL-3.0-or-later
"""The effect library.

Every effect is a small function of (context, params) that returns one value per
fixture, ordered left to right. There are three kinds, and a scene stacks one or
more of each:

- **color** effects give each fixture an RGB color,
- **level** effects give each fixture a brightness multiplier 0..1,
- **gate** effects switch fixtures fully on or off (strobes, blackout snaps) and
  are applied last.

Effects only use the fixture order, positions and groups, never channel numbers,
so the same scene works on 2 PARs or 40 mixed fixtures.
"""

from __future__ import annotations

import colorsys
import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .music import MusicState
from ..safety import max_per_beat

RGB = Tuple[float, float, float]


def hex_rgb(h: str) -> RGB:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore


@dataclass
class Ctx:
    n: int                     # number of fixtures
    xs: List[float]            # positions 0..1, left to right
    groups: List[List[str]]    # groups per fixture
    music: MusicState
    palette: List[RGB]
    seed: int = 0              # changes per scene, so random effects differ each time
    beat0: float = 0.0         # beat number when the scene started
    parts: Optional[Dict[str, List[int]]] = None   # "a"/"b" fixture roles, see split_parts
    ys: Optional[List[float]] = None   # depth 0..1, front of the stage to the back (None: unknown)

    def subset(self, idx: List[int]) -> "Ctx":
        return Ctx(n=len(idx), xs=[self.xs[i] for i in idx], groups=[self.groups[i] for i in idx],
                   music=self.music, palette=self.palette, seed=self.seed, beat0=self.beat0,
                   ys=[self.ys[i] for i in idx] if self.ys else None)

    @property
    def beat(self) -> float:
        return self.music.beat

    @property
    def scene_beat(self) -> float:
        return self.music.beat - self.beat0

    def rng(self, salt: int) -> random.Random:
        return random.Random(self.seed * 1000003 + salt)


@dataclass
class Effect:
    key: str
    name: str
    kind: str                  # color | level | gate | pixel
    description: str
    fn: Callable[[Ctx, dict], list]
    defaults: dict = field(default_factory=dict)
    needs: str = ""            # capability needed, e.g. "pan" for movers (later)


LIBRARY: Dict[str, Effect] = {}


def effect(key, name, kind, description, **defaults):
    def deco(fn):
        LIBRARY[key] = Effect(key, name, kind, description, fn, defaults)
        return fn
    return deco


# ============================================================================ helpers
def _order(ctx: Ctx, pattern: str) -> List[float]:
    """Each fixture's place 0..1 along a chase path."""
    n = ctx.n
    if n <= 1:
        return [0.0] * n
    xs = ctx.xs
    lo, hi = min(xs), max(xs)
    span = (hi - lo) or 1.0
    pos = [(x - lo) / span for x in xs]
    if pattern == "right_to_left":
        return [1 - p for p in pos]
    if pattern == "center_out":
        return [abs(p - 0.5) * 2 for p in pos]
    if pattern == "outside_in":
        return [1 - abs(p - 0.5) * 2 for p in pos]
    return pos


def _steps(ctx: Ctx, pattern: str) -> List[int]:
    """Discrete chase step for each fixture (fixtures at the same place share a step)."""
    places = _order(ctx, pattern)
    uniq = sorted(set(round(p, 4) for p in places))
    return [uniq.index(round(p, 4)) for p in places]


def _decay(phase: float, speed: float) -> float:
    return math.exp(-phase * speed)


# ============================================================================ color
@effect("wash", "Color wash", "color", "Whole rig in one palette color, crossfading to the next", bars=4)
def wash(ctx, p):
    period = p["bars"] * 4
    t = ctx.scene_beat / period
    i = int(t) % len(ctx.palette)
    f = min(1.0, (t - int(t)) * 4)          # fade in over the first quarter of each period
    a = ctx.palette[i]
    prev = ctx.palette[(i - 1) % len(ctx.palette)]
    c = tuple(prev[k] + (a[k] - prev[k]) * f for k in range(3))
    return [c] * ctx.n


@effect("cycle", "Color cycle", "color", "Steps through the palette on bars or beats", beats=4)
def cycle(ctx, p):
    i = int(ctx.scene_beat // p["beats"])
    return [ctx.palette[i % len(ctx.palette)]] * ctx.n


@effect("spread", "Palette spread", "color", "Palette spread across the rig, rotating each bar", beats=4)
def spread(ctx, p):
    shift = int(ctx.scene_beat // p["beats"])
    return [ctx.palette[(k + shift) % len(ctx.palette)] for k in _steps(ctx, "left_to_right")]


@effect("split", "Split colors", "color", "Left and right halves in different colors, swapping each phrase", bars=4)
def split(ctx, p):
    swap = int(ctx.scene_beat // (p["bars"] * 4)) % 2
    a, b = ctx.palette[0], ctx.palette[1 % len(ctx.palette)]
    if swap:
        a, b = b, a
    return [a if pos < 0.5 else b for pos in _order(ctx, "left_to_right")]


@effect("odd_even_color", "Odd/even colors", "color", "Alternating fixtures in two colors, swapping on the beat", beats=1)
def odd_even_color(ctx, p):
    swap = int(ctx.scene_beat // p["beats"]) % 2
    a, b = ctx.palette[0], ctx.palette[1 % len(ctx.palette)]
    return [(a if (k + swap) % 2 == 0 else b) for k in _steps(ctx, "left_to_right")]


@effect("rainbow", "Rainbow sweep", "color", "Hue rolls across the rig", bars=2)
def rainbow(ctx, p):
    t = ctx.scene_beat / (p["bars"] * 4)
    return [colorsys.hsv_to_rgb((t + pos * 0.6) % 1.0, 1.0, 1.0) for pos in _order(ctx, "left_to_right")]


@effect("white", "White", "color", "Plain white, for hits and blinders")
def white(ctx, p):
    return [(1.0, 1.0, 1.0)] * ctx.n


# ============================================================================ level
@effect("full", "Full", "level", "Everything at full")
def full(ctx, p):
    return [1.0] * ctx.n


@effect("chase", "Chase", "level", "Steps across the rig in patch order",
        pattern="left_to_right", beats=1.0, tail=0.25, floor=0.1)
def chase(ctx, p):
    steps = _steps(ctx, p["pattern"])
    m = max(steps) + 1 if steps else 1
    if p["pattern"] == "ping_pong":
        steps = _steps(ctx, "left_to_right")
        m = max(steps) + 1
        cycle_len = max(1, 2 * m - 2)
        k = int(ctx.scene_beat / p["beats"]) % cycle_len
        cur = k if k < m else cycle_len - k
    elif p["pattern"] == "random":
        rng = ctx.rng(int(ctx.scene_beat / p["beats"]))
        cur = rng.randrange(m)
    else:
        cur = int(ctx.scene_beat / p["beats"]) % m
    frac = (ctx.scene_beat / p["beats"]) % 1.0
    out = []
    for s in steps:
        if s == cur:
            out.append(1.0)
        elif p["tail"] > 0 and (cur - s) % m == 1:
            out.append(max(p["floor"], (1 - frac) * p["tail"]))
        else:
            out.append(p["floor"])
    return out


@effect("pulse", "Beat pulse", "level", "Kicks up on every beat and decays", every=1.0, depth=0.7, speed=5.0)
def pulse(ctx, p):
    ph = (ctx.beat / p["every"]) % 1.0
    v = 1 - p["depth"] + p["depth"] * _decay(ph, p["speed"])
    return [v] * ctx.n


@effect("breathe", "Breathe", "level", "Slow rise and fall", bars=2, depth=0.6)
def breathe(ctx, p):
    t = ctx.scene_beat / (p["bars"] * 4)
    v = 1 - p["depth"] * (0.5 + 0.5 * math.cos(2 * math.pi * t))
    return [v] * ctx.n


@effect("wave", "Wave", "level", "A soft brightness wave moving across the rig", pattern="left_to_right", bars=1, width=0.35)
def wave(ctx, p):
    t = (ctx.scene_beat / (p["bars"] * 4)) % 1.0
    out = []
    for pos in _order(ctx, p["pattern"]):
        d = min(abs(pos - t), 1 - abs(pos - t))
        out.append(max(0.08, math.exp(-(d / p["width"]) ** 2 * 3)))
    return out


@effect("odd_even", "Odd/even alternate", "level", "Two halves of the rig swap on the beat", beats=1.0, low=0.15)
def odd_even(ctx, p):
    swap = int(ctx.scene_beat / p["beats"]) % 2
    return [1.0 if (k + swap) % 2 == 0 else p["low"] for k in _steps(ctx, "left_to_right")]


@effect("ramp", "Intensity ramp", "level", "Rises through the section toward the drop", start=0.25)
def ramp(ctx, p):
    v = p["start"] + (1 - p["start"]) * ctx.music.section_progress ** 1.5
    return [v] * ctx.n


@effect("sparkle", "Sparkle", "level", "Short random twinkles", rate=0.5, density=0.3, base=0.15)
def sparkle(ctx, p):
    step = int(ctx.beat / p["rate"])
    rng = ctx.rng(step)
    ph = (ctx.beat / p["rate"]) % 1.0
    return [(_decay(ph, 4) if rng.random() < p["density"] else 0) * (1 - p["base"]) + p["base"]
            for _ in range(ctx.n)]


@effect("energy", "Follow energy", "level", "Brightness follows the music's loudness", floor=0.3)
def follow_energy(ctx, p):
    return [p["floor"] + (1 - p["floor"]) * ctx.music.energy] * ctx.n


@effect("punch", "Kick punch", "level", "Jumps with the kick drum (from the sound input when there is one)", floor=0.35)
def punch(ctx, p):
    return [p["floor"] + (1 - p["floor"]) * max(0.0, min(1.0, ctx.music.kick))] * ctx.n


@effect("fade_out", "Fade out", "level", "Dims through the section, for outros")
def fade_out(ctx, p):
    return [max(0.05, 1 - ctx.music.section_progress)] * ctx.n


@effect("comet", "Comet", "level", "A bright head runs across the rig with a fading tail",
        pattern="left_to_right", beats=2.0, tail=0.45, floor=0.08)
def comet(ctx, p):
    """Continuous, not stepped: the head sits between fixtures as it travels, so it reads
    as motion on a rig of four as well as forty."""
    head = (ctx.scene_beat / p["beats"]) % 1.0 * 1.25 - 0.1      # enters and leaves the rig
    out = []
    for pos in _order(ctx, p["pattern"]):
        behind = head - pos
        if behind < -0.08:
            v = 0.0
        elif behind < 0:
            v = 1 + behind / 0.08                                  # soft leading edge
        else:
            v = math.exp(-behind / max(0.01, p["tail"]) * 2.5)
        out.append(p["floor"] + (1 - p["floor"]) * v)
    return out


@effect("bounce", "Bounce", "level", "A soft spot glides end to end and back, eased at each end",
        beats=4.0, width=0.3, floor=0.12)
def bounce(ctx, p):
    t = (ctx.scene_beat / p["beats"]) % 1.0
    x = 0.5 - 0.5 * math.cos(2 * math.pi * t)                      # eased ping-pong 0..1..0
    return [p["floor"] + (1 - p["floor"]) * math.exp(-((pos - x) / p["width"]) ** 2 * 2.5)
            for pos in _order(ctx, "left_to_right")]


@effect("downbeat", "Downbeat accent", "level", "Full on the first beat of each bar, lower on the rest",
        low=0.55, speed=3.0)
def downbeat(ctx, p):
    ph = ctx.music.beat_in_bar + (ctx.beat % 1.0)
    hit = _decay(ph, p["speed"]) if ph < 1 else 0.0
    return [p["low"] + (1 - p["low"]) * max(hit, 0.0)] * ctx.n


@effect("gradient", "Gradient drift", "color", "Smooth blend of the palette across the rig, drifting slowly",
        bars=4)
def gradient(ctx, p):
    pal = ctx.palette
    m = len(pal)
    shift = ctx.scene_beat / (p["bars"] * 4)
    out = []
    for pos in _order(ctx, "left_to_right"):
        u = (pos * (m - 1 if m > 1 else 1) * 0.5 + shift) % m
        i, f = int(u), u - int(u)
        f = f * f * (3 - 2 * f)                                    # smoothstep between colours
        a, b = pal[i % m], pal[(i + 1) % m]
        out.append(tuple(a[k] + (b[k] - a[k]) * f for k in range(3)))
    return out


@effect("color_chase", "Colour chase", "color", "A second palette colour steps across the rig on the beat",
        pattern="left_to_right", beats=1.0)
def color_chase(ctx, p):
    steps = _steps(ctx, p["pattern"])
    m = max(steps) + 1 if steps else 1
    cur = int(ctx.scene_beat / p["beats"]) % m
    base, hit = ctx.palette[0], ctx.palette[1 % len(ctx.palette)]
    return [hit if s == cur else base for s in steps]


# ============================================================================ gates
@effect("strobe", "Strobe", "gate", "Fast flashes, in beats", per_beat=4)
def strobe(ctx, p):
    on = (ctx.beat * max_per_beat(ctx.music.bpm, p["per_beat"])) % 1.0 < 0.35
    return [on] * ctx.n


@effect("strobe_ramp", "Strobe ramp", "gate", "Strobe that speeds up through the end of a build", from_bar_fraction=0.75)
def strobe_ramp(ctx, p):
    prog = ctx.music.section_progress
    if prog < p["from_bar_fraction"]:
        return [True] * ctx.n
    k = (prog - p["from_bar_fraction"]) / (1 - p["from_bar_fraction"])
    per_beat = max_per_beat(ctx.music.bpm, 1 + int(k * 7))   # 1 -> 8 flashes per beat, capped
    return [(ctx.beat * per_beat) % 1.0 < 0.4] * ctx.n


@effect("random_strobe", "Per-fixture strobe", "gate", "Random fixtures flash", per_beat=4, density=0.4, for_beats=0)
def random_strobe(ctx, p):
    if p["for_beats"] and ctx.beat - ctx.music.section_start >= p["for_beats"]:
        return [True] * ctx.n       # only the opening beats of the section
    step = int(ctx.beat * max_per_beat(ctx.music.bpm, p["per_beat"]))
    rng = ctx.rng(step + 7)
    return [rng.random() < p["density"] for _ in range(ctx.n)]


@effect("snap", "Blackout snap", "gate", "Dark for the first beat of the scene", beats=1.0)
def snap(ctx, p):
    return [ctx.scene_beat >= p["beats"]] * ctx.n


def strobe_active(layer: "Layer", ctx: Ctx) -> bool:
    """Is this layer strobing right now? Feeds the strobe budget in safety.py."""
    p = {**LIBRARY[layer.effect].defaults, **layer.params}
    if layer.effect == "strobe":
        return True
    if layer.effect == "strobe_ramp":
        return ctx.music.section_progress >= p["from_bar_fraction"]
    if layer.effect == "random_strobe":
        return not (p["for_beats"] and ctx.beat - ctx.music.section_start >= p["for_beats"])
    return False


# ============================================================================ scenes
@dataclass
class Layer:
    effect: str
    params: dict = field(default_factory=dict)

    def run(self, ctx: Ctx):
        e = LIBRARY[self.effect]
        return e.fn(ctx, {**e.defaults, **{k: v for k, v in self.params.items() if k not in ("part", "group")}})

    def describe(self) -> dict:
        e = LIBRARY[self.effect]
        return {"effect": self.effect, "name": e.name, "kind": e.kind, "params": self.params,
                "summary": summarize(self)}


def summarize(layer: Layer) -> str:
    p = {**LIBRARY[layer.effect].defaults, **layer.params}
    if layer.effect.startswith("user_") and p.get("label"):
        return p["label"]
    if layer.effect == "chase":
        names = {"left_to_right": "left to right", "right_to_left": "right to left", "ping_pong": "ping-pong",
                 "center_out": "center out", "outside_in": "outside in", "random": "random"}
        return f"{names.get(p['pattern'], p['pattern'])}, {_beats(p['beats'])} per step"
    if layer.effect in ("pulse",):
        return f"every {_beats(p['every'])}"
    if layer.effect in ("cycle", "spread"):
        return f"new color every {_beats(p['beats'])}"
    if layer.effect in ("strobe",):
        return f"{p['per_beat']} flashes per beat"
    if layer.effect == "wave":
        return p["pattern"].replace("_", " ")
    return LIBRARY[layer.effect].description


def _beats(b: float) -> str:
    if b >= 4 and b % 4 == 0:
        return f"{int(b // 4)} bar{'s' if b > 4 else ''}"
    if b == 1:
        return "1 beat"
    return f"{b:g} beats" if b > 1 else f"1/{int(round(1 / b))} beat"


def split_parts(groups: List[List[str]]) -> Dict[str, List[int]]:
    """Two roles for the rig, so a scene can give them different jobs (bars wash while PARs
    chase). "a" is the biggest group, "b" everything else. With no groups, odd and even."""
    n = len(groups)
    count: Dict[str, int] = {}
    for gs in groups:
        for g in gs:
            count[g] = count.get(g, 0) + 1
    big = sorted((c, g) for g, c in count.items() if c < n)
    if big:
        g = big[-1][1]
        a = [i for i in range(n) if g in groups[i]]
    else:
        a = list(range(0, n, 2))
    b = [i for i in range(n) if i not in a]
    if not b:              # one fixture, or everything in one group
        b = list(a)
    return {"a": a, "b": b}


def part_names(groups: List[List[str]]) -> Dict[str, str]:
    """Human names for the two parts, for the control page."""
    parts = split_parts(groups)
    out = {}
    for k, idx in parts.items():
        common = set(groups[idx[0]]) if idx else set()
        for i in idx[1:]:
            common &= set(groups[i])
        out[k] = sorted(common)[0] if common else ("odd fixtures" if k == "a" else "even fixtures")
    return out


def apply_layers(ctx: Ctx, layers: Sequence[Layer]):
    """Run a stack of layers and return (colors, levels) per fixture.
    A layer with a ``part`` param ("a" or "b") only touches that part of the rig, and one
    with a ``group`` param only the fixtures in that group (none in it: the layer is skipped)."""
    colors: List[RGB] = [(1.0, 1.0, 1.0)] * ctx.n
    levels = [1.0] * ctx.n
    gates = [True] * ctx.n
    for layer in layers:
        kind = LIBRARY[layer.effect].kind
        if kind == "pixel":
            continue   # pixel layers run against a different layout in engine.pixels
        part = layer.params.get("part")
        group = layer.params.get("group")
        if part or group:
            if group:
                idx = [i for i, gs in enumerate(ctx.groups) if group in gs]
                if not idx:
                    continue
            else:
                parts = ctx.parts or split_parts(ctx.groups)
                idx = parts.get(part or "") or list(range(ctx.n))
            sub = layer.run(ctx.subset(idx))
            neutral: Any = {"color": None, "level": 1.0, "gate": True}[kind]
            vals: List[Any] = [neutral] * ctx.n
            for i, v in zip(idx, sub):
                vals[i] = v
            if kind == "color":
                vals = [v if v is not None else c for v, c in zip(vals, colors)]
        else:
            vals = layer.run(ctx)
        if kind == "color":
            colors = vals
        elif kind == "level":
            levels = [a * b for a, b in zip(levels, vals)]
        else:
            gates = [a and b for a, b in zip(gates, vals)]
    levels = [lv if g else 0.0 for lv, g in zip(levels, gates)]
    return colors, levels


def order_along(ctx: Ctx, pattern: str) -> List[float]:
    """Each fixture's place 0..1 along ``pattern`` (left_to_right, right_to_left,
    center_out, outside_in). Used by scene transitions."""
    return _order(ctx, pattern)
