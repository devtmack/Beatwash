"""Manual cue mode: capture, recall, fades, stacks, HTP/LTP, the auto/manual blend,
venue round-trip, Kill over cues, and safety limits on cue output."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.cues import MAX_FADE_S, CueEngine, clean, clean_cue, clean_state
from beatwash.engine.core import LiveEngine, Settings
from beatwash.engine.music import MusicSource, MusicState, Phrase, TrackInfo, place_in_phrases
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.safety import BUDGET_S, MANUAL_MAX_S, MAX_FLASH_HZ
from beatwash.server import create_app
from beatwash.show import Show
from beatwash.venues import VenueStore

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
TRACK = TrackInfo(title="Hard", mood="high", bpm=128, genre="Techno")
PHRASES = [Phrase("groove", 0, 64), Phrase("drop", 64, 64), Phrase("break", 128, 64), Phrase("drop", 192, 64)]
FOGGER = {"name": "Test fogger", "categories": ["Smoke"], "availableChannels": {
    "Fog": {"capability": {"type": "Fog"}}, "Dimmer": {"capability": {"type": "Intensity"}}},
    "modes": [{"name": "2ch", "channels": ["Fog", "Dimmer"]}]}
RED = {"intensity": 1.0, "color": [1, 0, 0]}
BLUE = {"intensity": 0.5, "color": [0, 0, 1]}


class Clock(MusicSource):
    name = "xdj"

    def state(self, now=None):
        m = MusicState(source="xdj", playing=True, bpm=128.0, beat=now * 128 / 60.0,
                       confidence=1.0, track=TRACK, phrases=PHRASES)
        place_in_phrases(m)
        return m


def rig(tmp_path, cues=True, fogger=False, **settings):
    lib = ProfileLibrary()
    patch = Patch.load(RIG)
    if fogger:
        lib.add("test-fogger", FOGGER, tmp_path / "profiles")
        patch.fixtures.append(PatchedFixture("fog1", "Fogger", "test-fogger", "2ch", 1, 500, groups=["PARs"]))
    eng = LiveEngine({"xdj": Clock()}, Settings(music="xdj", **settings), seed=3)
    if cues:
        eng.manual = CueEngine(tmp_path / "cues.json")
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    return show, eng, eng.manual


def add(ce, cid, states, fade=0.0, delay=0.0, name=None):
    ce.cues[cid] = clean_cue({"id": cid, "name": name or cid, "fade": fade, "delay": delay,
                              "states": states})


def stack(ce, n, *cids, merge="htp"):
    ce.configure(n, {"cues": list(cids), "merge": merge})


def at(show, t, fid="par-1"):
    show.compute(now=t)
    return show.states[fid]


# ------------------------------------------------------------------ capture and recall
def test_record_snapshots_the_look_and_recall_brings_it_back(tmp_path):
    show, eng, ce = rig(tmp_path)
    show.compute(now=10.0)
    before = {fid: (round(st.intensity, 4), tuple(round(c, 4) for c in st.color))
              for fid, st in eng.last_out.items()}
    cid = ce.record(show, eng, "Opening look", tag="green", fade=0)
    cue = ce.cues[cid]
    assert cue.name == "Opening look" and cue.tag == "green" and len(cue.states) == 6
    for fid, (lv, col) in before.items():
        assert cue.states[fid]["intensity"] == pytest.approx(lv, abs=1e-3)
        assert tuple(cue.states[fid]["color"]) == pytest.approx(col, abs=1e-3)
    # Much later the engine has moved on; recalling the cue puts the snapshot back.
    stack(ce, 1, cid)
    ce.go(1, now=200.0)
    show.compute(now=200.0)
    for fid, (lv, col) in before.items():
        assert show.states[fid].intensity == pytest.approx(lv, abs=1e-3)
        assert tuple(show.states[fid].color) == pytest.approx(col, abs=1e-3)


def test_record_only_selected_groups(tmp_path):
    show, eng, ce = rig(tmp_path)
    show.compute(now=5.0)
    cid = ce.record(show, eng, "Bars only", groups=["Bars"])
    assert sorted(ce.cues[cid].states) == ["bar-1", "bar-2"]
    with pytest.raises(ValueError):
        ce.record(show, eng, "Nothing", groups=["Movers"])


def test_recall_with_a_tap_plays_a_cue_outside_the_list(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    add(ce, "b", {"par-1": BLUE})
    stack(ce, 1, "a")
    ce.goto(1, "b", now=1.0)
    assert at(show, 1.0).color == pytest.approx((0, 0, 1))
    ce.go(1, now=2.0)                 # GO carries on with the list
    assert at(show, 2.0).color == pytest.approx((1, 0, 0))


# ------------------------------------------------------------------ fades
def test_fade_and_delay(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED}, fade=0)
    add(ce, "b", {"par-1": {"intensity": 0.2, "color": [0, 0, 1]}}, fade=2.0, delay=1.0)
    stack(ce, 1, "a", "b")
    ce.go(1, now=10.0)
    assert at(show, 10.0).intensity == pytest.approx(1.0)
    ce.go(1, now=20.0)
    assert at(show, 20.5).intensity == pytest.approx(1.0)      # still in the delay
    mid = at(show, 22.0)                                         # half way through the fade
    assert mid.intensity == pytest.approx(0.6)
    assert mid.color == pytest.approx((0.5, 0, 0.5))
    assert at(show, 23.0).intensity == pytest.approx(0.2)


def test_first_go_fades_in_from_the_auto_show(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED}, fade=4.0)
    stack(ce, 1, "a")
    ref, _, _ = rig(tmp_path, cues=False)
    auto = at(ref, 32.0).intensity
    ce.go(1, now=30.0)
    st = at(show, 32.0)
    assert st.intensity == pytest.approx(auto * 0.5 + 0.5, abs=1e-6)


def test_release_hands_back_over_the_cue_fade(tmp_path):
    show, eng, ce = rig(tmp_path)
    ref, _, _ = rig(tmp_path, cues=False)
    add(ce, "a", {"par-1": RED}, fade=2.0)
    stack(ce, 1, "a")
    ce.go(1, now=0.0)
    ce.release(1, now=10.0)
    assert at(show, 11.0).intensity == pytest.approx(at(ref, 11.0).intensity * 0.5 + 0.5, abs=1e-6)
    assert at(show, 12.5).intensity == pytest.approx(at(ref, 12.5).intensity)
    assert not ce.is_active(1)


def test_pause_freezes_the_fade_and_go_carries_on(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": {"intensity": 0.0, "color": [1, 1, 1]}}, fade=0)
    add(ce, "b", {"par-1": {"intensity": 1.0, "color": [1, 1, 1]}}, fade=4.0)
    stack(ce, 1, "a", "b")
    ce.go(1, now=0.0)
    ce.go(1, now=10.0)
    ce.pause(1, now=11.0)
    assert at(show, 11.0).intensity == pytest.approx(0.25)
    assert at(show, 30.0).intensity == pytest.approx(0.25)     # frozen
    ce.go(1, now=30.0)                                           # GO resumes, doesn't skip
    assert ce.pb(1).cue == "b"
    assert at(show, 32.0).intensity == pytest.approx(0.75)


# ------------------------------------------------------------------ stacks
def test_go_and_back_walk_the_stack(tmp_path):
    show, eng, ce = rig(tmp_path)
    for cid, lv in (("a", 0.2), ("b", 0.5), ("c", 0.9)):
        add(ce, cid, {"par-1": {"intensity": lv, "color": [1, 1, 1]}})
    stack(ce, 1, "a", "b", "c")
    seen = []
    for t, op in enumerate(["go", "go", "back", "go", "go", "go", "back", "back", "back"]):
        getattr(ce, op)(1, now=float(t))
        seen.append(ce.pb(1).cue)
        assert at(show, float(t)).intensity == pytest.approx(ce.cues[ce.pb(1).cue].states["par-1"]["intensity"])
    assert seen == ["a", "b", "a", "b", "c", "a", "a", "a", "a"]   # GO wraps; BACK stops at the top


def test_empty_playback_refuses_go(tmp_path):
    show, eng, ce = rig(tmp_path)
    with pytest.raises(ValueError):
        ce.go(2)
    with pytest.raises(KeyError):
        ce.go(99)


# ------------------------------------------------------------------ HTP / LTP
@pytest.mark.parametrize("first,second", [(1, 2), (2, 1)])
def test_htp_takes_the_highest_whatever_the_order(tmp_path, first, second):
    show, eng, ce = rig(tmp_path)
    add(ce, "lo", {"par-1": {"intensity": 0.6, "color": [1, 0, 0]}})
    add(ce, "hi", {"par-1": {"intensity": 0.8, "color": [0, 1, 0]}})
    stack(ce, 1, "lo")
    stack(ce, 2, "hi")
    ce.set_mode("PARs", "manual")
    ce.go(first, now=1.0)
    ce.go(second, now=2.0)
    st = at(show, 3.0)
    assert st.intensity == pytest.approx(0.8)
    assert st.color == pytest.approx((0, 1, 0))


def test_ltp_takes_the_latest(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "lo", {"par-1": {"intensity": 0.6, "color": [1, 0, 0]}})
    add(ce, "hi", {"par-1": {"intensity": 0.8, "color": [0, 1, 0]}})
    stack(ce, 1, "hi")
    stack(ce, 2, "lo", merge="ltp")
    ce.set_mode("PARs", "manual")
    ce.go(1, now=1.0)
    ce.go(2, now=2.0)
    st = at(show, 3.0)
    assert st.intensity == pytest.approx(0.6)
    assert st.color == pytest.approx((1, 0, 0))
    ce.set_fader(2, 0.5)             # an LTP fader crossfades from what's under it
    assert at(show, 3.0).intensity == pytest.approx(0.7)


def test_htp_scales_by_each_fader(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": {"intensity": 1.0, "color": [1, 1, 1]}})
    add(ce, "b", {"par-1": {"intensity": 0.5, "color": [1, 1, 1]}})
    stack(ce, 1, "a")
    stack(ce, 2, "b")
    ce.set_mode("PARs", "manual")
    ce.go(1, now=0.0)
    ce.go(2, now=0.0)
    ce.set_fader(1, 0.3)
    assert at(show, 1.0).intensity == pytest.approx(0.5)
    ce.set_fader(1, 0.9)
    assert at(show, 1.0).intensity == pytest.approx(0.9)


# ------------------------------------------------------------------ auto / manual / blend
def test_nothing_running_leaves_the_auto_show_untouched(tmp_path):
    show, eng, ce = rig(tmp_path)
    ref, _, _ = rig(tmp_path, cues=False)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    for t in (1.0, 7.3, 31.0, 33.9):           # groove, then the drop
        assert show.compute(now=t) == ref.compute(now=t)


def test_blend_follows_the_fader_and_hands_back(tmp_path):
    show, eng, ce = rig(tmp_path)
    ref, _, _ = rig(tmp_path, cues=False)
    add(ce, "a", {"par-1": RED, "par-2": RED})
    stack(ce, 1, "a")
    ce.go(1, now=0.0)
    for fader in (1.0, 0.75, 0.5, 0.25, 0.0):
        ce.set_fader(1, fader)
        auto = at(ref, 12.0)
        st = at(show, 12.0)
        assert st.intensity == pytest.approx(auto.intensity * (1 - fader) + fader, abs=1e-6)
        assert st.color[0] == pytest.approx(auto.color[0] * (1 - fader) + fader, abs=1e-6)
    assert show.compute(now=12.0) == ref.compute(now=12.0)      # fader down: all auto again


def test_auto_groups_ignore_playbacks_and_manual_groups_go_dark(tmp_path):
    show, eng, ce = rig(tmp_path)
    ref, _, _ = rig(tmp_path, cues=False)
    add(ce, "a", {"par-1": RED, "bar-1": RED})
    stack(ce, 1, "a")
    ce.set_mode("PARs", "auto")
    ce.set_mode("Bars", "manual")
    show.compute(now=5.0)
    ref.compute(now=5.0)
    assert show.states["par-1"].intensity == pytest.approx(ref.states["par-1"].intensity)   # auto
    assert show.states["bar-1"].intensity == 0.0          # manual, nothing up
    ce.go(1, now=5.0)
    show.compute(now=5.0)
    assert show.states["par-1"].intensity == pytest.approx(ref.states["par-1"].intensity)
    assert show.states["bar-1"].intensity == pytest.approx(1.0)
    assert show.states["bar-2"].intensity == 0.0          # manual, not in the cue
    with pytest.raises(ValueError):
        ce.set_mode("PARs", "loud")


# ------------------------------------------------------------------ venues
def test_venue_save_and_load_round_trip(tmp_path):
    show, eng, ce = rig(tmp_path)
    show.compute(now=3.0)
    cid = ce.record(show, eng, "Walk in", tag="purple", fade=2.5, delay=0.5)
    stack(ce, 3, cid, merge="ltp")
    ce.configure(3, {"name": "House"})
    ce.set_mode("Bars", "manual")
    ce.go(3, now=3.0)
    store = VenueStore(tmp_path / "venues", show, engine=eng)
    vid = store.save_current("The Basement")
    saved = json.loads((tmp_path / "venues" / f"{vid}.json").read_text())
    assert saved["cues"]["modes"] == {"Bars": "manual"}
    assert "fader" not in json.dumps(saved["cues"]) and "active" not in json.dumps(saved["cues"])
    before = ce.to_dict()

    ce.load_dict({"cues": [], "playbacks": [], "modes": {}})
    assert not ce.cues
    store.load(vid)
    assert ce.to_dict() == before
    assert not any(p.active for p in ce.playbacks)       # loading never starts a playback
    assert ce.cues[cid].tag == "purple" and ce.cues[cid].fade == 2.5
    assert store.list()[0]["cues"] == 1

    # export and import keep the cues
    vid2 = store.import_(store.export(vid))
    assert json.loads((tmp_path / "venues" / f"{vid2}.json").read_text())["cues"] == saved["cues"]


def test_venue_without_cues_keeps_the_current_cues(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    ce.go(1, now=0.0)
    store = VenueStore(tmp_path / "venues", show, engine=eng)
    store.apply({"format": "beatwash-venue", "version": 1, "name": "Old", "patch": show.patch.to_dict()})
    assert "a" in ce.cues and not ce.is_active(1)


def test_cues_survive_a_restart(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    again = CueEngine(tmp_path / "cues.json")
    assert again.to_dict() == ce.to_dict()
    assert not again.is_active(1)


# ------------------------------------------------------------------ kill and safety
def test_kill_overrides_cues(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {f: RED for f in ("par-1", "par-2", "par-3", "par-4", "bar-1", "bar-2")})
    stack(ce, 1, "a")
    ce.set_mode("PARs", "manual")
    ce.set_mode("Bars", "manual")
    ce.go(1, now=0.0)
    assert any(show.compute(now=1.0)[1])
    show.killed = True
    assert not any(show.compute(now=2.0)[1])
    ce.go(1, now=3.0)                       # a GO doesn't bring the lights back
    assert not any(show.compute(now=3.0)[1])
    with pytest.raises(ValueError):
        ce.record(show, eng, "Dark")
    show.killed = False
    assert any(show.compute(now=4.0)[1])


def test_blackout_and_master_apply_to_cues(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    ce.go(1, now=0.0)
    eng.settings.blackout = True
    frames = show.compute(now=1.0)
    assert show.states.get("par-1") is None or show.states["par-1"].intensity == 0.0
    assert not any(any(f) for f in frames.values())
    eng.settings.blackout = False
    show.master = 0.0
    assert not any(show.compute(now=1.0)[1])


def test_cues_never_store_fog_lasers_or_extras(tmp_path):
    show, eng, ce = rig(tmp_path, fogger=True, fog=True)
    show.compute(now=1.0)
    cid = ce.record(show, eng, "All")
    assert "fog1" not in ce.cues[cid].states
    st = clean_state({"intensity": 1, "color": [1, 0, 0], "fog": 1.0, "laser": 1, "extra": {"laser": 1}})
    assert set(st) == {"intensity", "color", "white", "amber", "uv", "pan", "tilt", "strobe_hz"}
    cues, _, _ = clean({"cues": [{"id": "x", "name": "x", "states": {"fog1": {"fog": 1, "intensity": 1}}}]})
    assert "fog" not in cues["x"].states["fog1"]


def test_cue_output_goes_through_the_fog_guard(tmp_path):
    show, eng, ce = rig(tmp_path, fogger=True)          # fog not armed
    add(ce, "a", {"par-1": RED, "fog1": {"intensity": 1.0}})
    stack(ce, 1, "a")
    ce.set_mode("PARs", "manual")
    ce.go(1, now=0.0)
    fog = next(f for f in show.patch.fixtures if f.id == "fog1")
    for t in range(0, 200):
        frame = show.compute(now=float(t))
        assert frame[1][fog.address - 1] == 0               # fog channel
        assert show.states["fog1"].fog == 0.0


def test_cue_strobe_is_capped_and_counts_toward_the_budget(tmp_path):
    show, eng, ce = rig(tmp_path, energy="chill")       # the engine itself won't strobe
    add(ce, "s", {"par-1": {"intensity": 1, "color": [1, 1, 1], "strobe_hz": 25}})
    assert ce.cues["s"].states["par-1"]["strobe_hz"] == MAX_FLASH_HZ
    add(ce, "s2", {"par-2": {"intensity": 1, "color": [1, 1, 1], "strobe_hz": 8}})
    stack(ce, 1, "s", "s2")
    ce.go(1, now=0.0)
    st = at(show, 0.1)
    assert 0 < st.strobe_hz <= MAX_FLASH_HZ
    # A cue holding a strobe lets go after the manual hold limit, like the Strobe key.
    assert at(show, MANUAL_MAX_S - 0.5).strobe_hz > 0
    assert at(show, MANUAL_MAX_S + 0.1).strobe_hz == 0
    assert at(show, MANUAL_MAX_S + 5).strobe_hz == 0
    assert at(show, MANUAL_MAX_S + 5).intensity == pytest.approx(1.0)   # the look stays
    # Each new strobe cue gets its own hold, but they all count toward the budget.
    t = MANUAL_MAX_S + 6
    held_off = False
    while t < 120:
        ce.go(1, now=t)
        for k in range(int(MANUAL_MAX_S * 20)):
            now = t + k / 20
            show.compute(now=now)
            if not eng.strobe_allowed:
                held_off = True
                assert all(s.strobe_hz == 0 for s in show.states.values())
        t += MANUAL_MAX_S
    assert held_off and eng.guard.used(t) <= BUDGET_S + 1


def test_cue_errors_never_stop_the_show(tmp_path):
    show, eng, ce = rig(tmp_path)
    ref, _, _ = rig(tmp_path, cues=False)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    ce.go(1, now=0.0)
    ce.frame = lambda *a: 1 / 0
    assert show.compute(now=5.0) == ref.compute(now=5.0)
    assert show.health()["errors"] == 0


def test_bad_values_are_clamped(tmp_path):
    c = clean_cue({"id": "a", "name": " Big  fade ", "fade": 1e9, "delay": -3, "tag": "neon",
                   "states": {"par-1": {"intensity": 7, "color": [2, -1, "x"], "pan": "nan"}}})
    assert c.name == "Big fade" and c.fade == MAX_FADE_S and c.delay == 0 and c.tag == "blue"
    assert c.states["par-1"]["intensity"] == 1.0 and c.states["par-1"]["color"] == [1.0, 0.0, 1.0]
    with pytest.raises(ValueError):
        clean({"format": "beatwash-cues", "version": 99})


# ------------------------------------------------------------------ MIDI, API and the iPad console
def test_midi_preset_drives_playbacks(tmp_path):
    from beatwash.midi import Event, Midi
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")

    class Backend:
        def names(self):
            return ["Pads"]

        def open(self, name):
            return None

    midi = Midi(show, eng, tmp_path / "midi.json", backend=Backend())
    midi.scan()
    midi.set_preset("Pads", "generic-8-fader-16-pad")
    midi.handle(Event("note:1:51", 1.0, True), "Pads")      # shift
    midi.handle(Event("note:1:42", 1.0, True), "Pads")      # GO playback 1
    assert ce.is_active(1)
    midi.handle(Event("note:1:42", 0.0, False), "Pads")
    midi.handle(Event("note:1:51", 0.0, False), "Pads")
    midi.handle(Event("cc:1:50", 0.5, None), "Pads")        # playback 1 fader
    assert ce.pb(1).fader == pytest.approx(0.5)
    midi.handle(Event("note:1:51", 1.0, True), "Pads")
    midi.handle(Event("note:1:46", 1.0, True), "Pads")      # release (fade 0)
    assert not ce.is_active(1)
    midi.learn("pb:2:go")                                    # and learnable like any action
    midi.handle(Event("note:2:60", 1.0, True), "Pads")
    assert midi.mapping["note:2:60"] == "pb:2:go"


def test_api_and_page(tmp_path):
    show, eng, ce = rig(tmp_path)
    client = TestClient(create_app(show, tmp_path / "profiles", engine=eng))
    assert client.get("/cues").status_code == 200
    show.compute(now=1.0)
    r = client.post("/api/cues", json={"name": "Hit", "tag": "red", "fade": 0.5, "groups": ["PARs"]})
    assert r.status_code == 200
    cue = r.json()["cues"][0]
    assert cue["name"] == "Hit" and cue["fixtures"] == ["par-1", "par-2", "par-3", "par-4"]
    assert client.put("/api/playbacks/1", json={"cues": [cue["id"]], "name": "Hits"}).status_code == 200
    r = client.post("/api/playbacks/1/go")
    assert r.json()["playbacks"][0]["active"] and r.json()["playbacks"][0]["cue_name"] == "Hit"
    assert client.post("/api/playbacks/1/fader", json={"value": 0.4}).json()["playbacks"][0]["fader"] == 0.4
    assert client.put("/api/cues/modes", json={"group": "Bars", "mode": "auto"}).json()["modes"] == {"Bars": "auto"}
    assert client.put(f"/api/cues/{cue['id']}", json={"fade": 3}).json()["cues"][0]["fade"] == 3
    assert client.post(f"/api/cues/{cue['id']}/update").status_code == 200
    assert client.post("/api/playbacks/9/go").status_code == 404
    assert client.post("/api/playbacks/2/go").status_code == 400            # no cues
    assert client.post("/api/playbacks/1/dance").status_code == 400
    show.killed = True
    assert client.post("/api/cues", json={"name": "x"}).status_code == 400
    show.killed = False
    assert client.post("/api/cues/release-all").json()["playbacks"][0]["active"] is False
    assert client.delete(f"/api/cues/{cue['id']}").json()["cues"] == []


def test_ipad_console_triggers_playbacks(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED}, name="Hit")
    stack(ce, 2, "a")
    client = TestClient(create_app(show, tmp_path / "profiles", engine=eng))
    with client.websocket_connect("/ws/console") as ws:
        assert ws.receive_json()["t"] == "hello"
        ws.send_json({"t": "pb", "n": 2, "do": "go", "seq": 1})
        ws.send_json({"t": "pb", "n": 2, "do": "fader", "value": 0.3, "seq": 2})
        acks, state = {}, None
        while len(acks) < 2 or state is None or not state["playbacks"][0]["active"]:
            msg = ws.receive_json()
            if msg["t"] == "ack":
                acks[msg["seq"]] = msg["ok"]
            elif msg["t"] == "state":
                state = msg
        assert acks == {1: True, 2: True}
        assert state["playbacks"] == [{"n": 2, "name": "Playback 2", "active": True, "cue": "Hit",
                                       "fader": 0.3, "paused": False}]


# ------------------------------------------------------------------ timeline
def tune(beat, playing=True, track=TRACK, phrases=PHRASES):
    return MusicState(source="xdj", playing=playing, bpm=128.0, beat=beat, track=track, phrases=phrases)


def timeline(ce, *entries, beat=0.0, track=TRACK):
    ce.timeline_tick(tune(beat, track=track), 0.0)
    for e in entries:
        ce.add_entry(e)


def test_timeline_fires_once_when_the_playhead_crosses_its_beat(tmp_path):
    _, _, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    timeline(ce, {"beat": 64, "pb": 1, "do": "go"})
    ce.timeline_tick(tune(63.9), 1.0)
    assert not ce.is_active(1)
    ce.timeline_tick(tune(64.02), 1.1)
    assert ce.is_active(1) and ce.playbacks[0].t0 == 1.1
    ce.timeline_tick(tune(64.2), 1.2)
    ce.timeline_tick(tune(65.0), 1.3)
    assert len(ce.fired) == 1 and ce.fired[0]["ok"]


def test_timeline_never_fires_on_load_seek_or_backwards(tmp_path):
    _, _, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    timeline(ce, {"beat": 64, "pb": 1, "do": "go"}, {"beat": 0, "pb": 1, "do": "go"})
    ce.timeline_tick(tune(0.0, playing=False), 0.0)        # loaded, cued at the start
    ce.timeline_tick(tune(70.0), 1.0)                     # jumped forward over 64
    ce.timeline_tick(tune(60.0), 2.0)                     # and back
    assert not ce.fired
    other = TrackInfo(title="Other", track_id="2")
    ce.timeline_tick(tune(63.9, track=other), 3.0)        # the lights move to another deck...
    ce.timeline_tick(tune(64.1), 3.1)                     # ...and back, past 64: not played through
    assert not ce.fired
    ce.timeline_tick(tune(64.2), 4.0)
    ce.timeline_tick(tune(63.5), 5.0)                     # a loop jumps back...
    ce.timeline_tick(tune(64.3), 5.5)                     # ...and plays through 64 again
    assert [e["beat"] for e in ce.fired] == [64]
    ce.timeline_tick(tune(0.0, playing=False), 6.0)       # cued at the top, then play: beat 0 fires
    ce.timeline_tick(tune(0.05), 6.1)
    assert [e["beat"] for e in ce.fired] == [64, 0]


def test_timeline_holds_off_while_killed_or_switched_off(tmp_path):
    _, _, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    timeline(ce, {"beat": 64, "pb": 1, "do": "go"}, {"beat": 128, "pb": 1, "do": "go"})
    ce.timeline_tick(tune(63.9), 1.0, killed=True)
    ce.timeline_tick(tune(64.1), 1.1, killed=True)
    assert not ce.is_active(1)
    ce.set_timeline_on(False)
    ce.timeline_tick(tune(127.9), 2.0)
    ce.timeline_tick(tune(128.1), 2.1)
    assert not ce.is_active(1)
    assert CueEngine(tmp_path / "cues.json").timeline_on is False


def test_timeline_actions(tmp_path):
    _, _, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    add(ce, "b", {"par-1": BLUE})
    add(ce, "c", {"par-2": RED})
    stack(ce, 1, "a", "b")
    timeline(ce, {"beat": 4, "pb": 1, "do": "go"}, {"beat": 8, "pb": 1, "do": "go"},
             {"beat": 12, "pb": 1, "do": "back"}, {"beat": 16, "pb": 1, "do": "goto", "cue": "c"},
             {"beat": 20, "pb": 1, "do": "release"}, {"beat": 24, "pb": 2, "do": "go"})
    seen = []
    for k in range(1, 26):
        ce.timeline_tick(tune(k + 0.01), float(k))
        seen.append(ce.playbacks[0].cue)
    assert seen[3:4] == ["a"] and seen[7] == "b" and seen[11] == "a" and seen[15] == "c"
    assert not ce.is_active(1)
    assert ce.fired[-1] == {"beat": 24, "pb": 2, "do": "go", "ok": False}     # playback 2 is empty: skipped
    with pytest.raises(ValueError):
        ce.add_entry({"beat": 4, "pb": 1, "do": "goto", "cue": "nope"})
    with pytest.raises(ValueError):
        ce.add_entry({"beat": 4, "pb": 9, "do": "go"})
    with pytest.raises(ValueError):
        ce.add_entry({"beat": 4, "pb": 1, "do": "fog"})


def test_timeline_is_per_track_and_found_again_on_another_stick(tmp_path):
    _, _, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    track = TrackInfo(title="Hard", artist="DJ", track_id="7")
    timeline(ce, {"beat": 64, "pb": 1, "do": "go"}, track=track)
    assert list(ce.timelines) == ["id:7"]
    same_id_other_song = TrackInfo(title="Soft", artist="DJ", track_id="7")
    ce.timeline_tick(tune(1.0, track=same_id_other_song), 1.0)
    assert ce.describe_timeline()["entries"] == []
    other_stick = TrackInfo(title="Hard", artist="DJ", track_id="391")
    ce.timeline_tick(tune(63.9, track=other_stick), 2.0)
    ce.timeline_tick(tune(64.1, track=other_stick), 2.1)
    assert ce.is_active(1)
    ce.timeline_tick(tune(1.0, phrases=[]), 3.0)          # no rekordbox phrases: no timeline
    assert not ce.describe_timeline()["available"]
    with pytest.raises(ValueError):
        ce.add_entry({"beat": 4, "pb": 1, "do": "go"})


def test_timeline_is_saved_with_cues_and_venues(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    add(ce, "b", {"par-1": BLUE})
    stack(ce, 1, "a")
    timeline(ce, {"beat": 64, "pb": 1, "do": "go"}, {"beat": 96, "pb": 1, "do": "goto", "cue": "b"})
    again = CueEngine(tmp_path / "cues.json")
    assert again.timelines == ce.timelines
    store = VenueStore(tmp_path / "venues", show, engine=eng)
    vid = store.save_current("Club")
    ce.delete("b")                                         # goes out of the timeline too
    assert [e["beat"] for e in ce.timelines["t:hard|"]["entries"]] == [64]
    store.load(vid)
    assert [e["beat"] for e in ce.timelines["t:hard|"]["entries"]] == [64, 96]
    ce.timeline_tick(tune(64.0), 0.0)
    ce.delete_entry(0)
    ce.delete_entry(0)
    assert ce.timelines == {}
    with pytest.raises(ValueError):
        ce.delete_entry(0)


def test_timeline_fires_through_the_engine(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    show.compute(now=1.0)
    ce.add_entry({"beat": 64, "pb": 1, "do": "go"})       # beat 64 is t = 30 s on the test clock
    assert at(show, 29.9).color != (1.0, 0.0, 0.0)
    st = at(show, 30.05)
    assert st.color == (1.0, 0.0, 0.0) and st.intensity == 1.0
    show.killed = True                                      # Kill still wins over a fired cue
    assert not any(show.compute(now=30.1)[1])


def test_timeline_api(tmp_path):
    show, eng, ce = rig(tmp_path)
    add(ce, "a", {"par-1": RED})
    stack(ce, 1, "a")
    client = TestClient(create_app(show, tmp_path / "profiles", engine=eng))
    assert client.post("/api/timeline", json={"beat": 64, "pb": 1, "do": "go"}).status_code == 400   # no music yet
    show.compute(now=1.0)
    tl = client.get("/api/cues").json()["timeline"]
    assert tl["available"] and tl["track"]["title"] == "Hard" and len(tl["phrases"]) == 4
    r = client.post("/api/timeline", json={"beat": 64, "pb": 1, "do": "go"})
    assert r.json()["timeline"]["entries"] == [{"beat": 64, "pb": 1, "do": "go"}]
    assert client.post("/api/timeline", json={"beat": 64, "pb": 0, "do": "go"}).status_code == 400
    assert client.put("/api/timeline", json={"on": False}).json()["timeline"]["on"] is False
    assert client.delete("/api/timeline/5").status_code == 404
    assert client.delete("/api/timeline/0").json()["timeline"]["entries"] == []


def test_simulated_xdj_tracks_have_ids(tmp_path):
    from beatwash.xdj.sim import XdjSim
    sim = XdjSim(tmp_path / "sim", t0=0.0)
    m = sim.state(now=10.0)
    assert m.track.track_id and m.phrases
