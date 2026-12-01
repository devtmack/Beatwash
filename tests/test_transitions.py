"""Scene transitions (fade, wipe, dip), palette glides and the newer effects."""

from beatwash.engine.core import RECIPES, TRANSITIONS, LiveEngine, Scene
from beatwash.engine.effects import LIBRARY, Ctx, Layer, apply_layers
from beatwash.engine.music import MusicState

from test_engine_features import Fixed, make_show

WHITE = [Layer("white"), Layer("full")]
RED = [Layer("cycle", {"beats": 64}), Layer("full")]


def setup(section="groove"):
    m = MusicState(source="xdj", playing=True, bpm=120, beat=10.0, section=section)
    eng = LiveEngine({"xdj": Fixed(m)}, seed=1)
    eng.settings.look = "Fire"                  # palette[0] is pure-ish red
    show = make_show(eng)
    eng.scene = Scene(section, WHITE, 1, 0.0)
    show.compute(now=0.0)
    return m, eng, show


def colors(show):
    return [show.states[f.id].color for f in show.patch.ordered()]


def levels(show):
    return [show.states[f.id].intensity for f in show.patch.ordered()]


def test_wipe_sweeps_the_new_scene_across_the_rig():
    m, eng, show = setup()
    new = Scene("groove", RED, 2, 10.0)
    eng._set_scene(new)
    new.transition, new.transition_beats = "wipe:left_to_right", 2.0
    eng.settings.hold = True
    m.beat = 10.8                               # 40% of the way through
    show.compute(now=10.0)
    greens = [c[1] for c in colors(show)]       # white has green, the red palette colour doesn't
    assert greens[0] < greens[-1], "the left end should already be the new colour"
    m.beat = 12.1
    show.compute(now=10.1)
    assert eng.fade_from is None


def test_dip_dims_then_rises():
    m, eng, show = setup()
    new = Scene("groove", RED, 2, 10.0)
    eng._set_scene(new)
    new.transition, new.transition_beats = "dip", 1.0
    eng.settings.hold = True
    m.beat = 10.45
    show.compute(now=10.0)
    low = max(levels(show))
    m.beat = 10.95
    show.compute(now=10.1)
    assert low < 0.5 and max(levels(show)) > low


def test_transitions_are_picked_from_the_section_table():
    m, eng, show = setup()
    seen = set()
    for seed in range(40):
        eng.scene = Scene("groove", WHITE, seed, 0.0)
        eng._set_scene(Scene("groove", RED, seed + 100, 32.0))
        seen.add((eng.scene.transition, eng.scene.transition_beats))
    assert seen <= set(TRANSITIONS["groove"]) and len(seen) >= 3


def test_entering_a_drop_still_hard_cuts_but_drop_changes_can_wipe():
    m, eng, show = setup()
    eng._set_scene(Scene("drop", RED, 5, 10.0))
    assert eng.fade_from is None
    kinds = set()
    for seed in range(30):
        eng.scene = Scene("drop", WHITE, seed, 0.0)
        eng._set_scene(Scene("drop", RED, seed + 50, 32.0))
        kinds.add(eng.scene.transition if eng.fade_from is not None else "cut")
    assert "cut" in kinds and any(k.startswith("wipe:") for k in kinds)


def test_hold_and_builds_never_transition():
    m, eng, show = setup("build")
    eng._set_scene(Scene("groove", RED, 2, 10.0))
    assert eng.fade_from is None                 # out of a build is a cut
    eng.settings.hold = True
    eng._set_scene(Scene("groove", WHITE, 3, 12.0))
    assert eng.fade_from is None


def test_look_change_glides():
    m, eng, show = setup()
    eng.scene = Scene("groove", [Layer("cycle", {"beats": 64}), Layer("full")], 1, 0.0)
    show.compute(now=100.0)
    before = colors(show)[0]
    eng.settings.look = "Deep ocean"
    show.compute(now=100.5)                     # the change is seen here; the glide starts
    show.compute(now=101.2)
    mid = colors(show)[0]
    show.compute(now=102.5)
    after = colors(show)[0]
    assert mid != before and mid != after
    assert all(min(a, b) - 1e-6 <= c <= max(a, b) + 1e-6 for a, b, c in zip(before, after, mid))


def _ctx(beat, n=6):
    return Ctx(n=n, xs=[i / (n - 1) for i in range(n)], groups=[[]] * n,
               music=MusicState(playing=True, bpm=120, beat=beat),
               palette=[(1, 0, 0), (0, 0, 1), (0, 1, 0)])


def test_comet_moves_and_has_a_tail():
    p = {**LIBRARY["comet"].defaults}
    a = LIBRARY["comet"].fn(_ctx(0.8), p)
    b = LIBRARY["comet"].fn(_ctx(1.2), p)
    assert a.index(max(a)) < b.index(max(b))
    head = b.index(max(b))
    assert head > 0 and p["floor"] < b[head - 1] < b[head]      # tail behind the head


def test_bounce_reaches_both_ends():
    fn, p = LIBRARY["bounce"].fn, LIBRARY["bounce"].defaults
    ends = {fn(_ctx(b * 0.25), p).index(max(fn(_ctx(b * 0.25), p))) for b in range(16)}
    assert 0 in ends and 5 in ends


def test_downbeat_accents_beat_one():
    fn, p = LIBRARY["downbeat"].fn, LIBRARY["downbeat"].defaults
    assert fn(_ctx(4.05), p)[0] > fn(_ctx(5.05), p)[0]


def test_gradient_blends_and_color_chase_steps():
    g = LIBRARY["gradient"].fn(_ctx(0.0), LIBRARY["gradient"].defaults)
    assert len({tuple(round(v, 3) for v in c) for c in g}) >= 4      # smooth, not stepped
    c0 = LIBRARY["color_chase"].fn(_ctx(0.0), LIBRARY["color_chase"].defaults)
    c1 = LIBRARY["color_chase"].fn(_ctx(1.0), LIBRARY["color_chase"].defaults)
    assert c0.index((0, 0, 1)) == 0 and c1.index((0, 0, 1)) == 1


def test_every_recipe_runs():
    for section, recipes in RECIPES.items():
        for layers in recipes:
            cs, ls = apply_layers(_ctx(37.3), layers)
            assert len(cs) == len(ls) == 6 and all(0 <= v <= 1 for v in ls), (section, layers)
