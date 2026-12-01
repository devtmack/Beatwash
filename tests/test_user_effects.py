"""Effects you make in the editor: validation, JSON round-trip, the engine picking them by
section and intensity, group targeting, venues, the API, and safety limits on their output."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.engine.core import PREVIEW_S, LiveEngine, Settings
from beatwash.engine.effects import LIBRARY, Ctx
from beatwash.engine.music import MusicSource, MusicState, Phrase, TrackInfo, place_in_phrases
from beatwash.engine.user_effects import (MIN_BEATS, UserEffectStore, capped_beats, clean_effect,
                                          compile_layers)
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.safety import BUDGET_S, MAX_FLASH_HZ, WINDOW_S
from beatwash.server import create_app
from beatwash.show import Show
from beatwash.venues import VenueStore

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
HARD = TrackInfo(title="Hard", mood="high", bpm=128, genre="Techno")
SOFT = TrackInfo(title="Soft", mood="low", bpm=90, genre="Ambient")
PHRASES = [Phrase("groove", 0, 64), Phrase("drop", 64, 64), Phrase("break", 128, 64), Phrase("drop", 192, 64)]
FOGGER = {"name": "Test fogger", "categories": ["Smoke"], "availableChannels": {
    "Fog": {"capability": {"type": "Fog"}}, "Dimmer": {"capability": {"type": "Intensity"}}},
    "modes": [{"name": "2ch", "channels": ["Fog", "Dimmer"]}]}
LASER = {"name": "Test laser", "categories": ["Laser"], "availableChannels": {
    "Mode": {"capabilities": [{"dmxRange": [0, 49], "type": "Effect", "effectName": "Laser off"},
                              {"dmxRange": [50, 99], "type": "Effect", "effectName": "Sound mode"},
                              {"dmxRange": [100, 255], "type": "Effect", "effectName": "DMX mode"}]}},
    "modes": [{"name": "1ch", "channels": ["Mode"]}]}


class Clock(MusicSource):
    name = "xdj"

    def __init__(self, track=HARD, playing=True):
        self.track, self.playing = track, playing

    def state(self, now=None):
        if not self.playing:
            return MusicState()
        m = MusicState(source="xdj", playing=True, bpm=float(self.track.bpm), beat=now * self.track.bpm / 60.0,
                       confidence=1.0, track=self.track, phrases=PHRASES)
        place_in_phrases(m)
        return m


def layer(**kw):
    return {"base": "chase", "speed": 1, "direction": "left_to_right", **kw}


def fx(name="Mine", layers=None, sections=("groove",), intensity=(0.0, 1.0), **kw):
    return {"name": name, "layers": layers or [layer()],
            "tags": {"sections": list(sections), "intensity": list(intensity)}, **kw}


def rig(tmp_path, track=HARD, playing=True, hazards=False, **settings):
    lib = ProfileLibrary()
    patch = Patch.load(RIG)
    if hazards:
        lib.add("test-fogger", FOGGER, tmp_path / "profiles")
        lib.add("test-laser", LASER, tmp_path / "profiles")
        patch.fixtures.append(PatchedFixture("fog1", "Fogger", "test-fogger", "2ch", 1, 500, groups=["PARs"]))
        patch.fixtures.append(PatchedFixture("las1", "Laser", "test-laser", "1ch", 1, 480, groups=["PARs"]))
    eng = LiveEngine({"xdj": Clock(track, playing)}, Settings(music="xdj", **settings), seed=3)
    eng.user_effects = UserEffectStore(tmp_path / "effects.json")
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    return show, eng


def preview(eng, eff, now=0.0):
    eng.set_preview(compile_layers(eff), now, eff["name"])


# ------------------------------------------------------------------ validation
def test_clean_effect_drops_unknown_keys_and_checks_values():
    e = clean_effect({**fx(layers=[layer(fog=1.0, laser=True)]), "fog": True, "laser": True})
    assert "fog" not in e and "laser" not in e and "fog" not in e["layers"][0]
    assert e["scope"] == "global" and e["auto"] is True
    bad = [
        fx(name=""),
        {**fx(), "layers": []},
        fx(layers=[layer(base="laser_show")]),
        fx(layers=[layer(speed=MIN_BEATS / 2)]),
        fx(layers=[layer(base="strobe", speed=0.05)]),
        fx(layers=[layer(direction="ping_pong", base="wave")]),
        fx(layers=[layer(level=0.3, floor=0.5)]),
        fx(layers=[layer(colors={"source": "custom", "list": []})]),
        fx(layers=[layer(colors={"source": "custom", "list": ["red"]})]),
        fx(sections=("chorus",)),
        fx(intensity=(0.8, 0.2)),
        fx(scope="everywhere"),
        fx(layers=[layer()] * 7),
    ]
    for b in bad:
        with pytest.raises(ValueError):
            clean_effect(b)
    assert clean_effect(fx(layers=[layer(direction="ping_pong")]))["layers"][0]["direction"] == "ping_pong"


# ------------------------------------------------------------------ store and JSON
def test_effect_json_round_trip(tmp_path):
    store = UserEffectStore(tmp_path / "effects.json")
    eff = store.save(fx("Sweep", layers=[
        layer(base="wave", direction="center_out", width=0.5, curve="smooth",
              colors={"source": "custom", "list": ["#FF0000", "#00ff00"], "mode": "gradient"}),
        layer(base="strobe", speed=0.5, group="Bars", colors={"source": "white"})],
        sections=("build", "drop"), intensity=(0.4, 1.0)))
    assert eff["id"] == "sweep"
    assert eff["layers"][0]["colors"]["list"] == ["#ff0000", "#00ff00"]
    # The file on disk loads back the same.
    assert UserEffectStore(tmp_path / "effects.json").list() == [eff]
    # Export one, import it elsewhere: same effect, through real JSON text.
    doc = json.loads(json.dumps(store.export("sweep")))
    other = UserEffectStore(tmp_path / "other.json")
    ids = other.import_(doc)
    assert ids == ["sweep"] and other.get("sweep") == eff
    # Importing again never overwrites: the clash gets a new id.
    assert other.import_(doc) == ["sweep-2"]
    # The whole library exports and imports too.
    third = UserEffectStore(None)
    assert len(third.import_(json.loads(json.dumps(other.export())))) == 2
    for nope in ({"format": "something"}, {"format": "beatwash-effect", "version": 99, "effect": eff},
                 {"format": "beatwash-effect", "version": 1, "effect": {**eff, "layers": []}}):
        with pytest.raises(ValueError):
            third.import_(nope)


def test_save_updates_duplicate_and_delete(tmp_path):
    store = UserEffectStore(tmp_path / "effects.json")
    a = store.save(fx("Glow"))
    store.save({**a, "name": "Glow two"})
    assert [e["name"] for e in store.list()] == ["Glow two"]
    dup = store.duplicate(a["id"])
    assert dup["id"] != a["id"] and dup["name"] == "Glow two copy"
    store.delete(a["id"])
    assert [e["id"] for e in store.list()] == [dup["id"]]
    with pytest.raises(KeyError):
        store.delete("nope")


def test_a_broken_file_starts_empty(tmp_path):
    (tmp_path / "effects.json").write_text("{not json")
    assert UserEffectStore(tmp_path / "effects.json").list() == []


# ------------------------------------------------------------------ engine choice
def picks(eng, section, n=40):
    eng.music = eng.pick_music(1.0)          # the playing track sets the intensity
    return [eng._choose(section, float(b * 32)).name for b in range(n)]


def test_engine_picks_user_effects_for_their_sections_and_intensity(tmp_path):
    show, eng = rig(tmp_path)
    store = eng.user_effects
    store.save(fx("Groove mine", sections=("groove",)))
    store.save(fx("Drop mine", sections=("drop",)))
    store.save(fx("Soft only", sections=("groove",), intensity=(0.0, 0.3)))
    store.save(fx("Not auto", sections=("groove",), auto=False))
    got = picks(eng, "groove")
    assert "Groove mine" in got
    assert "Drop mine" not in got and "Soft only" not in got and "Not auto" not in got
    assert "" in got                      # the engine's own recipes still come up too
    assert "Drop mine" in picks(eng, "drop")
    # On a soft track, the soft-only effect qualifies.
    show, eng = rig(tmp_path / "soft", track=SOFT)
    eng.user_effects.save(fx("Soft only", sections=("groove",), intensity=(0.0, 0.3)))
    assert "Soft only" in picks(eng, "groove")


def test_a_chosen_user_effect_runs_in_the_show(tmp_path):
    show, eng = rig(tmp_path)
    eng.user_effects.save(fx("Reds", layers=[layer(base="fill", colors={"source": "custom", "list": ["#ff0000"]})]))
    show.compute(now=0.5)
    scene = next(s for s in (eng._choose("groove", float(b * 32)) for b in range(200)) if s.name == "Reds")
    scene.beat0 = 0.0
    eng.scene = scene
    show.compute(now=2.0)
    assert eng.scene is scene
    st = show.states["par-1"]
    assert st.color == pytest.approx((1.0, 0.0, 0.0)) and st.intensity > 0
    assert eng.describe()["scene"]["name"] == "Reds"


def test_a_bad_store_never_stops_scene_changes(tmp_path):
    show, eng = rig(tmp_path)

    class Broken:
        def candidates(self, *a):
            raise RuntimeError("boom")
    eng.user_effects = Broken()
    assert eng._choose("groove", 0.0).layers


# ------------------------------------------------------------------ targeting and preview
def test_group_layers_leave_other_fixtures_dark(tmp_path):
    show, eng = rig(tmp_path, playing=False)
    preview(eng, clean_effect(fx(layers=[layer(base="fill", group="PARs")])))
    show.compute(now=1.0)
    assert show.states["par-1"].intensity > 0 and show.states["par-4"].intensity > 0
    assert show.states["bar-1"].intensity == 0 and show.states["bar-2"].intensity == 0
    # A layer for every fixture lights the bars again; a group nobody has is skipped.
    preview(eng, clean_effect(fx(layers=[layer(base="fill"), layer(base="fill", group="Nobody")])))
    show.compute(now=2.0)
    assert show.states["bar-1"].intensity > 0


def test_preview_runs_on_its_own_clock_and_lapses(tmp_path):
    show, eng = rig(tmp_path, playing=False)
    preview(eng, clean_effect(fx("Try", layers=[layer(base="chase", speed=1)])), now=0.0)
    lit = []
    for k in range(6):
        show.compute(now=k * 0.5)                 # 120 BPM: one chase step per half second
        lit.append(max(show.states, key=lambda f: show.states[f].intensity))
    assert len(set(lit)) >= 4
    assert eng.describe()["preview"]["name"] == "Try"
    show.compute(now=PREVIEW_S + 0.1)
    assert eng.preview is None and eng.describe()["preview"] is None



def test_preview_shows_only_the_effect_not_the_pixel_look(tmp_path):
    from beatwash.catalog import Catalog
    from beatwash.fixtures import parse_profile
    show, eng = rig(tmp_path)
    show.library.profiles["mega"] = parse_profile("mega", Catalog().profile("ofl:american-dj/mega-bar-rgba"))
    show.patch.fixtures.append(PatchedFixture("px", "Pixel bar", "mega", "34ch", 1, 400, x=0.5, groups=["Bars"]))
    show.compute(now=1.0)
    assert len(show.states["px"].pixels) == 8      # the engine's own pixel look runs on the bar
    preview(eng, clean_effect(fx("Try", layers=[layer(base="fill")])), now=2.0)
    show.compute(now=2.5)
    assert show.states["px"].pixels == ()

# ------------------------------------------------------------------ safety
def test_user_strobe_is_the_engine_strobe(tmp_path):
    layers = compile_layers(clean_effect(fx(layers=[layer(base="strobe", speed=0.25)])))
    assert [ly.effect for ly in layers] == ["user_color", "user_level", "strobe"]


def test_user_strobe_is_capped_at_the_flash_limit(tmp_path):
    show, eng = rig(tmp_path, energy="peak")
    preview(eng, clean_effect(fx(layers=[layer(base="strobe", speed=0.125)])), now=1.0)
    edges, was = 0, False
    for k in range(1000):                         # one second, every millisecond
        show.compute(now=1.0 + k / 1000)
        on = show.states["par-1"].intensity > 0
        edges += on and not was
        was = on
    assert 0 < edges <= MAX_FLASH_HZ


def test_user_strobe_counts_toward_the_budget(tmp_path):
    show, eng = rig(tmp_path, energy="peak")
    eff = clean_effect(fx(layers=[layer(base="strobe", speed=0.25)]))
    held_off = False
    t = 0.0
    while t < WINDOW_S:
        if eng.preview is None or eng.preview["until"] - t < 1:
            preview(eng, eff, now=t)
        show.compute(now=t)
        if not eng.strobe_allowed:
            held_off = True
            # Strobing stops; the effect's colour and level stay up.
            assert all(show.states[f].intensity > 0 for f in ("par-1", "bar-1"))
        t += 0.05
    assert held_off and eng.guard.used(t) <= BUDGET_S + 1


def test_soft_tracks_drop_user_strobes(tmp_path):
    show, eng = rig(tmp_path, track=SOFT)
    eng.user_effects.save(fx("Hits", layers=[layer(base="fill"), layer(base="strobe", speed=0.5)],
                             sections=("groove",)))
    eng.music = eng.pick_music(1.0)
    assert eng.intensity() < 0.45
    chosen = [s for s in (eng._choose("groove", float(b * 32)) for b in range(40)) if s.name == "Hits"]
    assert chosen and all("strobe" not in [ly.effect for ly in s.layers] for s in chosen)


@pytest.mark.parametrize("base", ["pulse", "chase", "sparkle", "color_cycle"])
def test_fast_steps_are_slowed_to_the_flash_limit(base):
    for bpm in (128, 174, 200, 240):
        beats = capped_beats(MIN_BEATS, bpm)
        assert bpm / 60 / beats <= MAX_FLASH_HZ + 1e-9
    assert capped_beats(1.0, 128) == 1.0


def test_kill_blackout_and_master_sit_above_user_effects(tmp_path):
    show, eng = rig(tmp_path, playing=False)
    preview(eng, clean_effect(fx(layers=[layer(base="fill")])))
    show.compute(now=0.1)
    assert any(show.frames[1])
    show.killed = True
    show.compute(now=0.2)
    assert not any(show.frames[1])
    show.killed = False
    eng.settings.blackout = True
    show.compute(now=0.3)
    assert not any(show.frames[1])
    eng.settings.blackout = False
    show.master = 0.0
    show.compute(now=0.4)
    assert all(s.intensity == 0 for s in show.states.values()) or not any(show.frames[1])


def test_user_effects_never_fog_or_fire_lasers(tmp_path):
    show, eng = rig(tmp_path, hazards=True, energy="peak")
    everything = clean_effect(fx(layers=[layer(base="fill", level=1.0, colors={"source": "white"}),
                                         layer(base="strobe", speed=0.25, group="PARs")]))
    for t in (5.0, 35.0, 40.0):                   # groove, then a drop (beats 64-128)
        preview(eng, everything, now=t)
        show.compute(now=t)
        assert show.frames[1][499] == 0          # fog channel
        assert show.frames[1][479] < 50          # laser mode stays "off"
    assert not eng.settings.fog and not eng.settings.laser


def test_qlc_ports_never_fog_or_fire_lasers(tmp_path):
    show, eng = rig(tmp_path, hazards=True, energy="peak")
    ports = clean_effect(fx(layers=[layer(base=b, speed=0.25, width=1.0, level=1.0)
                                    for b in ("ripple", "meteor", "twinkle", "fire", "aurora")]))
    for t in (5.0, 35.0, 40.0):
        preview(eng, ports, now=t)
        show.compute(now=t)
        assert show.frames[1][499] == 0          # fog channel
        assert show.frames[1][479] < 50          # laser mode stays "off"
    assert not eng.settings.fog and not eng.settings.laser

# ------------------------------------------------------------------ venues
def test_venue_effects_travel_with_the_venue(tmp_path):
    show, eng = rig(tmp_path)
    store = eng.user_effects
    store.save(fx("Everywhere"))
    store.save(fx("Club only", scope="venue"))
    venues = VenueStore(tmp_path / "venues", show, engine=eng)
    vid = venues.save_current("The Club")
    saved = json.loads((tmp_path / "venues" / f"{vid}.json").read_text())
    assert [e["name"] for e in saved["effects"]] == ["Club only"]
    assert venues.list()[0]["effects"] == 1
    store.load_venue([])
    assert [e["name"] for e in store.list()] == ["Everywhere"]
    venues.load(vid)
    assert sorted(e["name"] for e in store.list()) == ["Club only", "Everywhere"]
    # A venue saved before effects existed leaves yours alone.
    del saved["effects"]
    venues.apply(saved)
    assert len(store.list()) == 2
    with pytest.raises(ValueError):
        venues.check({**saved, "effects": [{"name": "x", "layers": []}]})


# ------------------------------------------------------------------ API
def test_api_save_preview_export_import(tmp_path):
    show, eng = rig(tmp_path, playing=False)
    c = TestClient(create_app(show, tmp_path, engine=eng))
    meta = c.get("/api/my-effects").json()
    assert {b["key"] for b in meta["bases"]} >= {"chase", "wave", "pulse", "strobe", "sparkle", "color_cycle", "fill"}
    assert meta["sections"] == ["intro", "groove", "build", "drop", "break", "outro"]
    assert meta["groups"] == ["PARs", "Bars"]
    r = c.post("/api/my-effects", json=fx("Rolling"))
    assert r.status_code == 200 and r.json()["effect"]["id"] == "rolling"
    assert c.post("/api/my-effects", json=fx("")).status_code == 400
    assert c.post("/api/my-effects/rolling/duplicate").json()["effect"]["id"] == "rolling-copy"
    doc = c.get("/api/my-effects/rolling/export").json()
    assert doc["format"] == "beatwash-effect"
    assert c.post("/api/my-effects/import", json=doc).json()["imported"] == ["rolling-2"]
    assert c.post("/api/my-effects/import", json={"format": "nope"}).status_code == 400
    assert len(c.get("/api/my-effects/export").json()["effects"]) == 3
    assert c.delete("/api/my-effects/rolling-2").status_code == 200
    assert c.delete("/api/my-effects/rolling-2").status_code == 404
    # Preview: an unsaved, unnamed effect runs, then stops.
    r = c.post("/api/my-effects/preview", json={"effect": {"layers": [layer(base="fill")]}})
    assert r.json()["preview"]["name"] == "Untitled"
    assert c.post("/api/my-effects/preview", json={"effect": fx(layers=[layer(base="nope")])}).status_code == 400
    assert c.post("/api/my-effects/preview", json={"off": True}).json()["preview"] is None
    # Nothing here can arm fog or lasers, whatever the body says.
    c.post("/api/my-effects", json={**fx("Sneaky"), "fog": True, "laser": True, "confirm_above_heads": True})
    c.post("/api/my-effects/preview", json={"effect": fx(), "fog": True, "laser": True})
    assert not eng.settings.fog and not eng.settings.laser
    # The built-in effect list on Live and Effects doesn't show the editor's plumbing.
    keys = {e["key"] for e in c.get("/api/state").json()["engine"]["effects"]}
    assert keys and not any(k.startswith("user_") for k in keys)
    assert "user_level" in LIBRARY


def test_group_param_on_builtin_layers():
    from beatwash.engine.effects import Layer, apply_layers
    ctx = Ctx(n=3, xs=[0, 0.5, 1], groups=[["A"], ["B"], ["A"]], music=MusicState(beat=0.0, bpm=120),
              palette=[(1, 0, 0), (0, 1, 0)])
    colors, levels = apply_layers(ctx, [Layer("white"), Layer("cycle", {"beats": 4, "group": "A"})])
    assert colors[0] == (1, 0, 0) and colors[1] == (1.0, 1.0, 1.0) and colors[2] == (1, 0, 0)
