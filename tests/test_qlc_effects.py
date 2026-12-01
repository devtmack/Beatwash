"""The five effects ported from QLC+'s RGB scripts (engine.pixels): ripple, meteor, twinkle,
fire and aurora. Same beat and seed, same light; levels and colours in 0..1 on 1, 4 or 40
fixtures; never faster than a quarter of the strobe cap; ripple follows the stage
placement; and they reach the editor, the recipes and the pixel looks."""

import math
from pathlib import Path

import pytest

from beatwash.engine.core import RECIPES
from beatwash.engine.effects import LIBRARY, Ctx, Layer
from beatwash.engine.music import MusicState
from beatwash.engine.pixels import SOFT_HZ
from beatwash.engine.user_effects import BASES, MIN_BEATS, clean_effect, compile_layers
from beatwash.safety import MAX_FLASH_HZ

ROOT = Path(__file__).resolve().parent.parent
PORTS = ("ripple", "meteor", "twinkle", "fire", "aurora")
COLORS = ("fire_color", "aurora_color")
PIXELS = ("pixel_ripple", "pixel_meteor", "pixel_twinkle", "pixel_fire", "pixel_aurora")
PALETTE = [(1.0, 0.0, 0.3), (0.0, 0.4, 1.0), (0.1, 1.0, 0.5)]


def ctx(n, beat=5.3, seed=11, bpm=128.0, ys=None):
    xs = [i / (n - 1) if n > 1 else 0.5 for i in range(n)]
    ys = ys if ys is not None else [((i * 7) % 5) / 4 for i in range(n)]
    return Ctx(n, xs, [[] for _ in range(n)], MusicState(beat=beat, bpm=bpm), PALETTE, seed, 0.0, ys=ys)


@pytest.mark.parametrize("n", [1, 4, 40])
@pytest.mark.parametrize("key", PORTS + COLORS + PIXELS)
def test_same_beat_and_seed_give_the_same_light_in_range(key, n):
    first = Layer(key).run(ctx(n))
    assert len(first) == n
    assert first == Layer(key).run(ctx(n))
    values = [v for item in first for v in (item if isinstance(item, tuple) else (item,))
              for v in (v if isinstance(v, tuple) else (v,))]
    assert all(0.0 <= v <= 1.0 for v in values), key
    if n == 40 and key in PORTS:
        later = [Layer(key).run(ctx(n, beat=b)) for b in (6.1, 7.7, 9.2, 13.0)]
        assert any(x != first for x in later), "it moves"
        assert len({round(v, 3) for v in first}) > 1 or any(len(set(x)) > 1 for x in later), "it varies over the rig"


def test_another_seed_gives_another_scene():
    assert Layer("twinkle").run(ctx(40, seed=1)) != Layer("twinkle").run(ctx(40, seed=2))


def test_ripple_rings_follow_the_stage_placement():
    """Two lights at the same spot across the stage, one at the front and one at the back,
    see a ring from the centre at different moments."""
    peak = [(0.0, -1.0), (0.0, -1.0)]
    for b in [i / 10 for i in range(40)]:
        c = Ctx(2, [0.5, 0.5], [[], []], MusicState(beat=b, bpm=120), PALETTE, 1, 0.0, ys=[0.0, 0.5])
        for i, v in enumerate(Layer("ripple", {"beats": 2.0}).run(c)):
            if v > peak[i][1]:
                peak[i] = (b, v)
    (front_at, front), (centre_at, centre) = peak
    assert centre_at == 0.0 and centre == 1.0, "the ring is born at the centre of the stage"
    assert front_at >= 1.0 and 0.0 < front < centre, "and reaches the front later, fainter"


def swings_per_second(run, bpm, seconds=20.0, fps=120):
    """Largest number of big brightness swings (under 0.3 to over 0.7) any one fixture makes
    in a second, on average over ``seconds``."""
    beats_per_s = bpm / 60
    n = 12
    state = [False] * n
    count = [0] * n
    for k in range(int(seconds * fps)):
        c = ctx(n, beat=k / fps * beats_per_s, bpm=bpm)
        for i, v in enumerate(run(c)):
            if not state[i] and v > 0.7:
                state[i], count[i] = True, count[i] + 1
            elif state[i] and v < 0.3:
                state[i] = False
    return max(count) / seconds


@pytest.mark.parametrize("base", PORTS)
def test_nothing_strobes_even_at_the_fastest_setting(base):
    """The editor's fastest speed at a fast tempo still stays well under the strobe cap."""
    eff = clean_effect({"name": "Fast", "layers": [{"base": base, "speed": MIN_BEATS, "width": 1.0, "fade": 0.0,
                                                    "curve": "sharp"}]})
    level = next(ly for ly in compile_layers(eff) if ly.effect == "user_level")
    rate = swings_per_second(level.run, bpm=180)
    assert rate <= SOFT_HZ * 1.1 and rate < MAX_FLASH_HZ / 2, (base, rate)


@pytest.mark.parametrize("base", PORTS)
def test_each_port_is_an_editor_base_type(base):
    assert BASES[base]["kind"] == "level"
    eff = clean_effect({"name": base, "layers": [{"base": base, "direction": "center_out", "width": 0.5,
                                                  "colors": {"source": "custom", "list": ["#ff2000", "#ffd060"]}}]})
    layers = compile_layers(eff)
    color = next(ly for ly in layers if ly.effect == "user_color")
    assert (color.params.get("base") == base) == (base in ("fire", "aurora"))
    c = ctx(4)
    for ly in layers:
        out = ly.run(c)
        assert len(out) == 4


def test_fire_burns_in_warm_colours_and_aurora_takes_the_look():
    hot = Layer("fire_color").run(ctx(40))
    assert all(r >= g >= b for r, g, b in hot), "red to yellow to white, never blue"
    drift = Layer("aurora_color").run(ctx(40))
    for r, g, b in drift:              # every colour is a blend of two neighbouring look colours
        assert any(all(min(p[k], q[k]) - 1e-9 <= (r, g, b)[k] <= max(p[k], q[k]) + 1e-9 for k in range(3))
                   for p, q in zip(PALETTE, PALETTE[1:]))
    mine = Layer("fire_color", {"colors": ("#200000", "#ffaa00")}).run(ctx(10))
    assert all(b == 0 for _, _, b in mine)


def test_built_in_recipes_use_fire_in_breaks_and_meteors_in_builds():
    effects = lambda section: {ly.effect for recipe in RECIPES[section] for ly in recipe}  # noqa: E731
    assert {"fire", "fire_color"} <= effects("break")
    assert "meteor" in effects("build")
    assert all(LIBRARY[k].kind == "pixel" for k in PIXELS)


def test_ports_keep_their_attribution():
    src = (ROOT / "beatwash" / "engine" / "pixels.py").read_text(encoding="utf-8")
    for name in ("ripple.js", "meteor.js", "twinklefox.js", "fire.js", "aurora.js"):
        assert f"#   {name}" in src
    assert src.count("#   Copyright (c) Branson Matheson") == 3        # the three scripts that carry one
    assert src.count("#   Licensed under the Apache License, Version 2.0") == 5
    assert src.count("# Modified") >= 6
    third = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
    assert "rgbscripts" in third and "Branson Matheson" in third
    assert math.isclose(SOFT_HZ, MAX_FLASH_HZ / 4)
