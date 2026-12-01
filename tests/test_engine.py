import numpy as np
import pytest

from beatwash.engine.audio import SR, BeatTracker
from beatwash.engine.core import RECIPES, LiveEngine, Settings
from beatwash.engine.effects import LIBRARY, Ctx, Layer, apply_layers
from beatwash.engine.music import MusicState, SimMusic
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.show import Show
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def synth(bpm, layout, seed=0):
    """A synthetic dance track: kick + offbeat hats in grooves and drops, hats rising in builds."""
    rng = np.random.default_rng(seed)
    beat_s = 60 / bpm
    t = np.arange(int(SR * beat_s)) / SR
    kick = np.sin(2 * np.pi * 55 * t * np.exp(-t * 8)) * np.exp(-t * 12)
    hat = rng.standard_normal(len(t)) * np.exp(-np.maximum(0, t - beat_s / 2) * 80) * (t > beat_s / 2) * 0.15
    pad = 0.05 * np.sin(2 * np.pi * 220 * t)
    out, labels = [], []
    for name, bars in layout:
        for b in range(bars * 4):
            x = pad.copy()
            if name in ("groove", "drop"):
                x = x + kick * 0.9 + hat
            if name == "build":
                x = x + hat * (1 + b / (bars * 4) * 3)
            out.append(x.astype(np.float32))
            labels.append(name)
    return np.concatenate(out), labels


@pytest.mark.parametrize("bpm", [122, 128, 140])
def test_tempo_and_phase(bpm):
    audio, _ = synth(bpm, [("groove", 16)])
    tr = BeatTracker()
    for i in range(0, len(audio), 512):
        tr.feed(audio[i:i + 512])
    assert abs(tr.bpm - bpm) < 1.5
    phase = tr.beat % 1.0
    assert min(phase, 1 - phase) < 0.12       # within ~1/8 beat of the kick


def test_sections_from_audio():
    audio, labels = synth(126, [("groove", 8), ("break", 4), ("build", 4), ("drop", 8)])
    tr = BeatTracker()
    beat_len = int(SR * 60 / 126)
    seen = {}
    for i in range(0, len(audio), 512):
        tr.feed(audio[i:i + 512])
        bar = (i // beat_len) // 4
        seen[bar] = tr.section
    assert seen[11] == "break"
    assert seen[15] == "build"
    assert seen[20] == "drop"


def test_sim_music_phrases_and_countdown():
    sim = SimMusic(bpm=120, t0=0.0)
    m = sim.state(now=0.0)
    assert m.section == "intro" and m.playing
    # 60 bars in = 240 beats = 120 s: inside the first drop (bars 40-56)? 16+16+8 = 40 -> drop starts bar 40
    m = sim.state(now=(40 * 4 - 8) * 0.5)     # 2 bars before the drop
    assert m.section == "build" and m.beats_to_drop == pytest.approx(8)


def ctx_for(n, beat, palette=((1, 0, 0), (0, 1, 0), (0, 0, 1))):
    return Ctx(n=n, xs=[i / (n - 1) for i in range(n)], groups=[[]] * n,
               music=MusicState(beat=beat, bpm=120, playing=True), palette=list(palette))


def test_chase_left_to_right_and_back():
    lit = []
    for beat in range(4):
        lv = Layer("chase", {"pattern": "left_to_right", "beats": 1, "tail": 0, "floor": 0}).run(ctx_for(4, beat + 0.1))
        lit.append(lv.index(1.0))
    assert lit == [0, 1, 2, 3]
    lit = [Layer("chase", {"pattern": "right_to_left", "beats": 1, "tail": 0, "floor": 0}).run(ctx_for(4, b + .1)).index(1.0)
           for b in range(4)]
    assert lit == [3, 2, 1, 0]
    lit = [Layer("chase", {"pattern": "ping_pong", "beats": 1, "tail": 0, "floor": 0}).run(ctx_for(4, b + .1)).index(1.0)
           for b in range(6)]
    assert lit == [0, 1, 2, 3, 2, 1]


def test_center_out_lights_middle_first():
    lv = Layer("chase", {"pattern": "center_out", "beats": 1, "tail": 0, "floor": 0}).run(ctx_for(6, 0.1))
    assert lv[2] == 1.0 and lv[3] == 1.0 and lv[0] == 0


def test_gate_turns_fixtures_off():
    colors, levels = apply_layers(ctx_for(4, 0.1), [Layer("full"), Layer("snap", {"beats": 1})])
    assert levels == [0, 0, 0, 0]
    colors, levels = apply_layers(ctx_for(4, 1.1), [Layer("full"), Layer("snap", {"beats": 1})])
    assert levels == [1, 1, 1, 1]


def test_every_effect_runs():
    for key in LIBRARY:
        vals = Layer(key).run(ctx_for(5, 7.3))
        assert len(vals) == 5, key


def test_every_recipe_runs():
    for section, recipes in RECIPES.items():
        for r in recipes:
            colors, levels = apply_layers(ctx_for(6, 13.7), r)
            assert len(colors) == 6 and all(0 <= lv <= 1 for lv in levels), section


def make_show(engine):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(engine)
    return show


def test_engine_drives_all_fixtures_and_flashes_on_drop():
    sim = SimMusic(bpm=120, t0=0.0)
    eng = LiveEngine({"sim": sim}, seed=1)
    show = make_show(eng)
    show.compute(now=10.0)
    assert len(show.states) == 6
    drop_start = 40 * 4 * 0.5            # bar 40 at 120 BPM
    show.compute(now=drop_start - 1)     # in the build
    show.compute(now=drop_start + 0.05)  # first beat of the drop: white hit
    st = list(show.states.values())
    assert all(s.color == (1.0, 1.0, 1.0) and s.intensity > 0.8 for s in st)
    assert eng.describe()["music"]["section"] == "drop"


def test_overrides():
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, seed=2)
    show = make_show(eng)
    eng.settings.blackout = True
    show.compute(now=30.0)
    assert all(s.intensity == 0 for s in show.states.values())
    eng.settings.blackout = False
    eng.settings.strobe = True
    vals = set()
    for k in range(20):
        show.compute(now=30.0 + k * 0.03)
        vals |= {s.intensity for s in show.states.values()}
    assert vals == {0.0, 1.0}


def test_idle_without_music():
    eng = LiveEngine({}, seed=3)
    show = make_show(eng)
    show.compute(now=5.0)
    assert eng.scene.section == "idle"
    assert all(0 < s.intensity <= 1 for s in show.states.values())


def test_hold_keeps_scene():
    sim = SimMusic(bpm=120, t0=0.0)
    eng = LiveEngine({"sim": sim}, seed=4)
    show = make_show(eng)
    show.compute(now=1.0)
    first = eng.scene
    eng.settings.hold = True
    show.compute(now=60.0)
    assert eng.scene is first
