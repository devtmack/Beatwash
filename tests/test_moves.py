"""Movement shapes for moving heads: the newer ones (Lissajous, diamond, square, leaf)
are deterministic, stay in range, spread their phase across a row of heads, keep the
tilt floor, and an effect can pick one."""

import math

import pytest

from beatwash.engine.core import SECTION_SHAPES, TILT_MIN, LiveEngine
from beatwash.engine.moves import PREFIX, SHAPES, SPREAD_SHAPES, offset, phase, shape_of
from beatwash.engine.music import MusicSource, MusicState, Phrase, place_in_phrases
from beatwash.engine.user_effects import clean_effect
from beatwash.render import LightState

TS = [k * 2 * math.pi / 97 for k in range(200)]


@pytest.mark.parametrize("shape", SPREAD_SHAPES)
def test_shapes_are_deterministic_and_in_range(shape):
    a = [offset(shape, t) for t in TS]
    assert a == [offset(shape, t) for t in TS]
    assert all(-1.0 - 1e-9 <= v <= 1.0 + 1e-9 for p in a for v in p)
    assert len({(round(x, 3), round(y, 3)) for x, y in a}) > 20, "it moves"


@pytest.mark.parametrize("shape", SPREAD_SHAPES)
def test_one_cycle_comes_back_to_the_start(shape):
    for t in (0.0, 0.7, 2.0):
        assert offset(shape, t + 2 * math.pi) == pytest.approx(offset(shape, t), abs=1e-9)


def test_the_corners_are_where_they_should_be():
    assert offset("diamond", 0.0) == pytest.approx((0.0, 1.0))
    assert offset("diamond", math.pi / 2) == pytest.approx((1.0, 0.0))
    assert offset("square", 0.0) == pytest.approx((-1.0, 1.0))
    assert offset("square", math.pi) == pytest.approx((1.0, -1.0))
    assert offset("leaf", math.pi / 4) == pytest.approx((0.0, 0.0), abs=1e-9), "each leaf comes back to the middle"


def test_phase_spread_for_one_two_and_eight_heads():
    assert phase(0, 1) == 0.0
    assert [phase(i, 2) for i in range(2)] == pytest.approx([0.0, math.pi / 2])
    eight = [phase(i, 8) for i in range(8)]
    assert eight[0] == 0.0 and eight == sorted(eight) and len(set(eight)) == 8
    assert eight[-1] < math.pi, "the row spreads over half a cycle, so the last head never laps the first"
    steps = [b - a for a, b in zip(eight, eight[1:])]
    assert steps == pytest.approx([steps[0]] * 7), "evenly spaced"


def test_movers_value_picks_a_shape_and_nothing_else():
    assert shape_of(PREFIX + "lissajous") == "lissajous"
    assert shape_of("shape:nope") == "" and shape_of("DJ") == "" and shape_of("") == ""
    assert set(SHAPES) >= set(SPREAD_SHAPES)
    assert all(s in SHAPES for opts in SECTION_SHAPES.values() for s in opts)
    eff = clean_effect({"name": "Liss", "layers": [{"base": "pulse"}], "movers": "shape:lissajous"})
    assert eff["movers"] == "shape:lissajous"


# ------------------------------------------------------------------ in the engine
class Head:
    def __init__(self, i, n):
        self.id, self.x, self.point_at = f"h{i}", (i + 0.5) / n, ""


class Fixed(MusicSource):
    name = "xdj"

    def __init__(self, m):
        self.m = m

    def state(self, now=None):
        return self.m


def music(beat, section="groove"):
    m = MusicState(playing=True, bpm=128.0, beat=beat, phrases=[Phrase(section, 0, 256)])
    place_in_phrases(m)
    return m


def run(shape, n, beats, section="groove"):
    eng = LiveEngine({"xdj": Fixed(music(0.0, section))}, seed=1)
    heads = [Head(i, n) for i in range(n)]
    path = []
    for b in beats:
        out = {h.id: LightState(1.0, (1, 1, 1)) for h in heads}
        eng._pos.clear()                 # no smoothing, so each frame is the shape itself
        eng._move(heads, music(b, section), section, 0.0, out, movers=PREFIX + shape)
        path.append([(out[h.id].pan, out[h.id].tilt) for h in heads])
    return path


@pytest.mark.parametrize("shape", SPREAD_SHAPES)
@pytest.mark.parametrize("n", [1, 2, 8])
def test_engine_runs_the_shape_in_range_above_the_tilt_floor(shape, n):
    beats = [b * 0.37 for b in range(120)]
    a, b = run(shape, n, beats), run(shape, n, beats)
    assert a == b, "deterministic"
    for frame in a:
        assert all(0.0 <= p <= 1.0 and TILT_MIN <= t <= 1.0 for p, t in frame)
    if n > 1:
        assert all(len(set(frame)) == n for frame in a[1:]), "each head is somewhere else on the shape"


def test_the_tilt_floor_holds_in_the_biggest_section():
    for shape in SPREAD_SHAPES:
        frames = run(shape, 8, [b * 0.11 for b in range(200)], section="drop")
        assert min(t for f in frames for _, t in f) >= TILT_MIN
