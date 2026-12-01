"""Drum fills, track mood, key colors, live audio blended into the XDJ, speed and flash."""

from pathlib import Path

from beatwash.engine.core import FILL, FILL_INTO_DROP, KEY_LOOK, PEAK_EXTRAS, LiveEngine
from beatwash.engine.keys import camelot, key_palette
from beatwash.engine.music import MusicSource, MusicState, Phrase, SimMusic, TrackInfo, place_in_phrases
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.show import Show
from beatwash.xdj.anlz import build_anlz, build_pssi, read_structure, to_phrases

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def make_show(engine):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(engine)
    return show


class Fixed(MusicSource):
    def __init__(self, m: MusicState, name="xdj"):
        self.m, self.name = m, name

    def state(self, now=None):
        return self.m


def test_pssi_fill_round_trip(tmp_path):
    # intro 16 bars with a fill in its last bar, chorus without
    tag = build_pssi("high", 129, [(1, 1, 61), (65, 5, 0)])
    p = tmp_path / "ANLZ0000.EXT"
    p.write_bytes(build_anlz([tag]))
    s = read_structure(p)
    assert s.phrases[0].fill and s.phrases[0].fill_beat == 61 and not s.phrases[1].fill
    ph = to_phrases(s)
    assert [x.section for x in ph] == ["intro", "build", "drop"]   # a build is carved before the drop
    assert ph[0].fill_start is None and ph[1].fill_start == 60.0 and ph[-1].fill_start is None


def test_fill_moves_to_carved_build(tmp_path):
    tag = build_pssi("mid", 161, [(1, 2, 93), (97, 9, 0)])   # 24-bar verse, fill in its last bar, chorus
    p = tmp_path / "ANLZ0000.EXT"
    p.write_bytes(build_anlz([tag]))
    ph = to_phrases(read_structure(p))
    assert [x.section for x in ph] == ["groove", "build", "drop"]
    assert ph[1].fill_start == 92.0


def test_in_fill_flag():
    m = MusicState(playing=True, beat=61.0, phrases=[Phrase("groove", 0, 64, 60.0), Phrase("drop", 64, 64)])
    place_in_phrases(m)
    assert m.in_fill and m.next_section == "drop"
    m.beat = 59.0
    place_in_phrases(m)
    assert not m.in_fill


def test_engine_lays_fill_over_scene():
    eng = LiveEngine({}, seed=1)
    m = MusicState(playing=True, bpm=128, beat=61.0, phrases=[Phrase("groove", 0, 64, 60.0), Phrase("drop", 64, 64)])
    place_in_phrases(m)
    assert eng._fill_layers(m, "groove") == FILL_INTO_DROP
    m.phrases[1].section = "break"
    place_in_phrases(m)
    assert eng._fill_layers(m, "groove") == FILL
    assert eng._fill_layers(m, "build") == []
    eng.settings.fills = False
    assert eng._fill_layers(m, "groove") == []


def test_sim_track_has_fills_and_mood():
    sim = SimMusic(bpm=120, t0=0.0)
    m = sim.state(now=(16 * 4 - 2) * 0.5)        # last bar of the 16-bar intro
    assert m.in_fill and m.track.mood == "high"


def test_camelot_parsing():
    assert camelot("8A") == (8, "A") and camelot("Am") == (8, "A") and camelot("C") == (8, "B")
    assert camelot("F#m") == (11, "A") and camelot("Bb") == (6, "B") and camelot("12B") == (12, "B")
    assert camelot("") is None and camelot("13A") is None and camelot("H") is None


def test_neighbour_keys_get_neighbour_colors():
    import colorsys
    hue = lambda k: colorsys.rgb_to_hsv(*key_palette(k)[0])[0]
    assert abs(hue("8A") - hue("9A")) < 0.1
    assert abs(hue("8A") - hue("2A")) > 0.3


def test_key_look_uses_track_key():
    m = MusicState(playing=True, bpm=126, beat=10, track=TrackInfo(key="4A"))
    eng = LiveEngine({"xdj": Fixed(m)}, seed=1)
    eng.settings.look = KEY_LOOK
    assert eng.palette(m) == key_palette("4A")
    m.track.key = ""
    assert eng.palette(m) != key_palette("4A")          # falls back to a fixed look


def test_live_audio_blends_into_xdj():
    x = MusicState(source="xdj", playing=True, bpm=126, beat=10, energy=0.8, kick=0.0)
    a = MusicState(source="audio", playing=True, bpm=125.7, beat=3, energy=0.2, kick=0.9)
    eng = LiveEngine({"xdj": Fixed(x), "audio": Fixed(a, "audio")}, seed=1)
    m = eng.pick_music(0.0)
    assert m.source == "xdj" and m.beat == 10                 # timing stays with the XDJ
    assert m.live_audio and m.kick == 0.9 and abs(m.energy - 0.5) < 1e-6


def test_low_mood_skips_peak_extras():
    drop = PEAK_EXTRAS["drop"][0]
    hi = MusicState(playing=True, bpm=126, energy=1.0, track=TrackInfo(mood="high"))
    lo = MusicState(playing=True, bpm=126, energy=1.0, track=TrackInfo(mood="low"))
    eng = LiveEngine({}, seed=3)
    eng.music = hi
    assert any(ly is drop for _ in range(10) for ly in eng._choose("drop", 0).layers)
    eng.music = lo
    assert not any(ly is drop for _ in range(10) for ly in eng._choose("drop", 0).layers)


def test_double_time_doubles_chase_speed():
    from beatwash.engine.effects import Layer
    from beatwash.engine.core import Scene
    m = MusicState(source="xdj", playing=True, bpm=120, beat=0.0, section="groove")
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
    eng.settings.speed = 2.0
    assert lit_at(2.2) == [4]


def test_flash_is_white_and_lets_go():
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, seed=2)
    show = make_show(eng)
    eng.settings.flash = True
    show.compute(now=20.0)
    assert all(s.intensity == 1.0 and s.color == (1.0, 1.0, 1.0) for s in show.states.values())
    show.compute(now=26.0)
    assert not eng.settings.flash


def test_same_track_gets_the_same_scenes():
    def scenes(seed):
        m = MusicState(playing=True, bpm=126, beat=0, track=TrackInfo(title="Song", artist="A"))
        eng = LiveEngine({}, seed=seed)
        eng.music = m
        return [[ly.effect for ly in eng._choose(sec, b).layers] for sec, b in
                (("intro", 0), ("groove", 64), ("drop", 160), ("drop", 192))]
    assert scenes(1) == scenes(99)                       # engine seed doesn't matter for a known track


def test_groove_changes_crossfade_but_drops_cut():
    from beatwash.engine.core import Scene
    from beatwash.engine.effects import Layer
    m = MusicState(source="xdj", playing=True, bpm=120, beat=10.0, section="groove")
    eng = LiveEngine({"xdj": Fixed(m)}, seed=1)
    show = make_show(eng)
    red = Scene("groove", [Layer("white"), Layer("full")], 1, 0.0)
    eng.scene = red
    show.compute(now=1.0)
    blue = Scene("groove", [Layer("cycle", {"beats": 64}), Layer("full")], 2, 10.0)
    eng._set_scene(blue)
    m.beat = 10.5                                         # half way through the 1-beat fade
    eng.settings.hold = True
    show.compute(now=1.1)
    c = list(show.states.values())[0].color
    assert 0.3 < c[0] < 0.9                               # between white and the palette color
    eng._set_scene(Scene("drop", [Layer("white"), Layer("full")], 3, 10.0))
    assert eng.fade_from is None
def test_audio_sections_fill_in_when_track_has_no_phrases():
    x = MusicState(source="xdj", playing=True, bpm=126, beat=100.5, section="groove")
    a = MusicState(source="audio", playing=True, bpm=126, beat=40.5, section="drop", section_start=36.0)
    eng = LiveEngine({"xdj": Fixed(x), "audio": Fixed(a, "audio")}, seed=1)
    m = eng.pick_music(0.0)
    assert m.section == "drop" and m.section_start == 96.0
    x2 = MusicState(source="xdj", playing=True, bpm=126, beat=10, phrases=[Phrase("intro", 0, 64)])
    place_in_phrases(x2)
    eng2 = LiveEngine({"xdj": Fixed(x2), "audio": Fixed(a, "audio")}, seed=1)
    assert eng2.pick_music(0.0).section == "intro"       # rekordbox phrases win when there are some


def test_parts_follow_groups():
    from beatwash.engine.effects import part_names, split_parts
    groups = [["PARs"], ["PARs"], ["Bars"], ["Bars"], ["PARs"], ["PARs"]]
    assert split_parts(groups) == {"a": [0, 1, 4, 5], "b": [2, 3]}
    assert part_names(groups) == {"a": "PARs", "b": "Bars"}
    assert split_parts([[], [], []]) == {"a": [0, 2], "b": [1]}


def test_part_layer_only_touches_its_part():
    from beatwash.engine.effects import Ctx, Layer, apply_layers
    groups = [["PARs"], ["PARs"], ["Bars"], ["Bars"]]
    m = MusicState(playing=True, bpm=120, beat=0.0)
    ctx = Ctx(n=4, xs=[0, .33, .66, 1], groups=groups, music=m, palette=[(1, 0, 0), (0, 0, 1)], seed=1)
    # PARs chase (one lit at a time), bars stay at full
    colors, levels = apply_layers(ctx, [Layer("cycle"), Layer("chase", {"pattern": "left_to_right", "beats": 1,
                                                                         "floor": 0.0, "tail": 0.0, "part": "a"})])
    assert levels[2] == levels[3] == 1.0
    assert sorted(levels[:2]) == [0.0, 1.0]
    # a part colour layer leaves the other part's colour alone
    colors, _ = apply_layers(ctx, [Layer("cycle"), Layer("white", {"part": "b"})])
    assert colors[0] == (1, 0, 0) and colors[2] == (1.0, 1.0, 1.0)
def test_moving_heads_move_and_stay_out_of_faces(tmp_path):
    from beatwash.patch import PatchedFixture
    lib = ProfileLibrary()
    lib.add("test-mover", {
        "name": "Test mover", "categories": ["Moving Head"],
        "availableChannels": {"Pan": {"capability": {"type": "Pan"}}, "Tilt": {"capability": {"type": "Tilt"}},
                              "Dimmer": {"capability": {"type": "Intensity"}},
                              "Red": {"capability": {"type": "ColorIntensity", "color": "Red"}},
                              "Green": {"capability": {"type": "ColorIntensity", "color": "Green"}},
                              "Blue": {"capability": {"type": "ColorIntensity", "color": "Blue"}}},
        "modes": [{"name": "6ch", "channels": ["Pan", "Tilt", "Dimmer", "Red", "Green", "Blue"]}]}, tmp_path)
    patch = Patch.load(RIG)
    for i, x in enumerate((0.3, 0.7)):
        patch.fixtures.append(PatchedFixture(id=f"mh{i}", name=f"Mover {i}", profile="test-mover", mode="6ch",
                                             address=100 + i * 6, x=x))
    eng = LiveEngine({"sim": SimMusic(bpm=120, t0=0.0)}, seed=1)
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    pans, tilts, worst_step = [], [], 0
    prev = None
    for k in range(int(240 * 25)):                    # four minutes, through every section
        show.compute(now=1.0 + k / 25)
        fr = show.frames[1]
        p0, t0 = fr[99], fr[100]
        pans.append(p0)
        tilts.append(t0)
        if prev is not None:
            worst_step = max(worst_step, abs(p0 - prev))
        prev = p0
    assert max(pans) - min(pans) > 60                 # they really move
    assert min(tilts) >= int(0.35 * 255)              # never pointed down at the crowd
    assert worst_step < 40                            # section changes swing, they don't snap
