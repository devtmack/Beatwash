"""Per-fixture brightness curves and tap tempo."""

import pytest

from beatwash.controls import change_engine
from beatwash.engine.core import LiveEngine, Scene
from beatwash.engine.effects import Layer
from beatwash.engine.music import MusicState
from beatwash.patch import Patch, _fixture_from_dict
from beatwash.render import CURVES, LightState, apply_curve

from test_engine_features import Fixed, make_show


def test_curve_keeps_ends_and_darkens_the_middle():
    for name in CURVES:
        assert apply_curve(LightState(intensity=0.0), name).intensity == 0.0
        assert apply_curve(LightState(intensity=1.0), name).intensity == 1.0
    mids = [apply_curve(LightState(intensity=0.5), n).intensity for n in ("linear", "soft", "medium", "deep")]
    assert mids == sorted(mids, reverse=True) and mids[0] == 0.5 and mids[-1] < 0.2


def test_curve_scales_pixel_levels_and_unknown_is_linear():
    st = LightState(intensity=1.0, pixels=(((1, 1, 1), 0.5),))
    assert apply_curve(st, "deep").pixels[0][1] == pytest.approx(0.5 ** 3.0)
    assert apply_curve(st, "nonsense") is st


def test_curve_saves_and_bad_value_falls_back():
    p = Patch.from_dict({"fixtures": [{"id": "a", "name": "A", "profile": "x", "mode": "y", "curve": "deep"}]})
    assert Patch.from_dict(p.to_dict()).fixtures[0].curve == "deep"
    assert _fixture_from_dict({"id": "a", "name": "A", "profile": "x", "mode": "y", "curve": "sharp"}).curve == "linear"
    assert _fixture_from_dict({"id": "a", "name": "A", "profile": "x", "mode": "y"}).curve == "linear"


def _steady_show():
    m = MusicState(source="xdj", playing=True, bpm=120, beat=0.0, section="groove")
    eng = LiveEngine({"xdj": Fixed(m)}, seed=1)
    show = make_show(eng)
    eng.settings.hold = True
    eng.scene = Scene("groove", [Layer("fill", {"level": 0.5})], 1, 0.0)
    return eng, show


def test_show_applies_curve_to_that_fixture_only():
    eng, show = _steady_show()
    other = show.patch.fixtures[1].id
    show.compute(now=1.0)
    lin = show.frames[1]
    show.patch.fixtures[0].curve = "deep"
    show.compute(now=1.0)
    deep = show.frames[1]
    start = show.patch.fixtures[0].address - 1
    assert sum(deep[start:start + 10]) < sum(lin[start:start + 10])
    o = show.patch.get(other).address - 1
    assert deep[o:o + 10] == lin[o:o + 10]


def test_kill_still_zeroes_a_curved_fixture():
    eng, show = _steady_show()
    for f in show.patch.fixtures:
        f.curve = "soft"
    show.killed = True
    show.compute(now=1.0)
    assert not any(show.frames[1])


def test_tap_tempo_validates_and_clears():
    eng, _ = _steady_show()
    assert change_engine(eng, {"tap_bpm": 128.04})["tap_bpm"] == 128.0
    assert change_engine(eng, {"tap_bpm": 0})["tap_bpm"] == 0
    for bad in (30, 400):
        with pytest.raises(ValueError):
            change_engine(eng, {"tap_bpm": bad})
    assert "tap_bpm" not in eng.settings.SAVED


def test_tap_tempo_speeds_up_effects():
    m = MusicState(source="xdj", playing=True, bpm=100, beat=0.0, section="groove")
    eng = LiveEngine({"xdj": Fixed(m)}, seed=1)
    show = make_show(eng)
    eng.settings.hold = True
    eng.scene = Scene("groove", [Layer("chase", {"pattern": "left_to_right", "beats": 1, "floor": 0, "tail": 0})], 1, 0.0)

    def lit_at(beat):
        m.beat = beat
        show.compute(now=1.0)
        order = [f.id for f in show.patch.ordered()]
        return [i for i, fid in enumerate(order) if show.states[fid].intensity > 0.5]
    assert lit_at(2.2) == [2]
    eng.settings.tap_bpm = 200.0          # tapped at double the music's tempo
    assert lit_at(2.2) == [4]
    eng.settings.speed = 0.5              # and the ×½ key still works on top
    assert lit_at(2.2) == [2]


# ---- energy modes take effect on the running scene

def _drop_engine(energy="peak"):
    from beatwash.engine.core import STROBE_EFFECTS
    m = MusicState(source="xdj", playing=True, bpm=128, beat=0.0, section="drop", section_start=0.0)
    eng = LiveEngine({"xdj": Fixed(m)}, seed=3)
    show = make_show(eng)
    change_engine(eng, {"energy": energy})
    for b in range(0, 200, 4):
        m.beat = m.section_start = float(b)
        show.compute(now=1.0 + b)
        if any(ly.effect in STROBE_EFFECTS for ly in eng.scene.layers):
            return eng, show, m
    raise AssertionError("no strobing scene in peak")


def test_switching_to_chill_replaces_a_strobing_scene():
    from beatwash.engine.core import STROBE_EFFECTS
    eng, show, m = _drop_engine()
    change_engine(eng, {"energy": "chill"})
    m.beat += 0.5
    show.compute(now=500.0)
    assert not any(ly.effect in STROBE_EFFECTS for ly in eng.scene.layers)
    assert eng.settings.energy == "chill"


def test_chill_never_strobes_even_when_the_look_is_held():
    from beatwash.engine.core import STROBE_EFFECTS
    eng, show, m = _drop_engine()
    eng.settings.hold = True            # a held scene isn't replaced, but Chill still strips its strobes
    change_engine(eng, {"energy": "chill"})
    m.beat += 0.5
    show.compute(now=500.0)
    assert any(ly.effect in STROBE_EFFECTS for ly in eng.scene.layers)
    # the frame is what the scene gives with its strobes taken out
    show.compute(now=501.0)
    got = [round(st.intensity, 3) for st in show.states.values()]
    eng.scene.layers = [ly for ly in eng.scene.layers if ly.effect not in STROBE_EFFECTS]
    show.compute(now=501.0)
    assert got == [round(st.intensity, 3) for st in show.states.values()]


def test_same_energy_does_not_restart_the_scene():
    eng, show, m = _drop_engine()
    before = eng.scene
    change_engine(eng, {"energy": "peak"})
    show.compute(now=600.0)
    assert eng.scene is before
