"""Fog: nothing unless armed, short bursts on drops, cooldown, hourly cap, off on blackout."""

from pathlib import Path

from beatwash.engine.core import LiveEngine, Settings
from beatwash.engine.music import MusicSource, MusicState, Phrase, TrackInfo, place_in_phrases
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.safety import FOG_MAX_BURST_S, FogGuard
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
FOGGER = {"name": "Test fogger", "categories": ["Smoke"], "availableChannels": {
    "Fog": {"capability": {"type": "Fog"}}, "Dimmer": {"capability": {"type": "Intensity"}}},
    "modes": [{"name": "2ch", "channels": ["Fog", "Dimmer"]}]}
HARD = TrackInfo(title="Hard", mood="high", bpm=140, genre="Dubstep")
SOFT = TrackInfo(title="Soft", mood="low", bpm=98, genre="Deep House")
PHRASES = [Phrase("groove", 0, 64), Phrase("drop", 64, 64), Phrase("break", 128, 64), Phrase("drop", 192, 64)]


class Clock(MusicSource):
    name = "xdj"

    def __init__(self, track, bpm=120.0):
        self.track, self.bpm = track, bpm

    def state(self, now=None):
        m = MusicState(source="xdj", playing=True, bpm=self.bpm, beat=now * self.bpm / 60.0,
                       confidence=1.0, track=self.track, phrases=PHRASES)
        place_in_phrases(m)
        return m


def rig_with_fog(tmp_path, track=HARD, energy="auto", armed=True):
    lib = ProfileLibrary()
    lib.add("test-fogger", FOGGER, tmp_path / "profiles")
    patch = Patch.load(RIG)
    patch.fixtures.append(PatchedFixture("fog1", "Fogger", "test-fogger", "2ch", 1, 500))
    eng = LiveEngine({"xdj": Clock(track)}, Settings(energy=energy, music="xdj", fog=armed), seed=1)
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    return show, eng, patch


def fog_byte(show, patch):
    f = next(f for f in patch.fixtures if f.id == "fog1")
    return show.frames[1][f.address - 1]


def run(show, patch, start, end, fps=20):
    out = []
    t = start
    while t < end:
        show.compute(now=t)
        out.append((t, fog_byte(show, patch)))
        t += 1.0 / fps
    return out


def test_guard_needs_arming_and_limits_bursts():
    g = FogGuard(burst_s=4, cooldown_s=60, hour_cap_s=10)
    assert not g.request(0) and g.level(0) == 0 and g.last_refused == "not armed"
    g.arm(True, 0)
    assert g.request(0) and g.level(1) > 0 and g.level(4.1) == 0
    assert not g.request(10) and g.last_refused == "cooling down"
    assert g.request(10, manual=True)           # the button skips the cooldown
    assert g.request(100)                       # only 2 s of the 10 s cap left
    assert g.level(101.5) > 0 and g.level(102.1) == 0
    assert not g.request(200) and g.last_refused == "hourly limit reached"
    assert g.request(3700)                      # an hour later it's back


def test_burst_never_longer_than_max():
    g = FogGuard(hour_cap_s=1000)
    g.arm(True, 0)
    g.request(0, seconds=60, manual=True)
    assert g.level(FOG_MAX_BURST_S - 0.1) > 0 and g.level(FOG_MAX_BURST_S + 0.1) == 0


def test_disarming_stops_a_burst_at_once():
    g = FogGuard()
    g.arm(True, 0)
    g.request(0)
    g.arm(False, 1)
    assert g.level(1.5) == 0
    g.arm(True, 2)
    assert g.level(2.5) == 0


def test_no_fog_unless_armed(tmp_path):
    show, eng, patch = rig_with_fog(tmp_path, armed=False)
    assert all(v == 0 for _, v in run(show, patch, 30, 70))


def test_fog_puffs_at_the_drop_only(tmp_path):
    show, eng, patch = rig_with_fog(tmp_path)
    vals = run(show, patch, 1, 130)                     # drop at beat 64 = 32 s at 120 BPM
    on = [t for t, v in vals if v > 0]
    assert on and 32 <= min(on) < 33 and max(on) < 32 + 4.1
    # the second drop (beat 192 = 96 s) is 64 s later: still inside the 90 s cooldown
    assert not [t for t in on if t > 90]


def test_soft_tracks_and_chill_get_no_fog(tmp_path):
    for kw in ({"track": SOFT}, {"energy": "chill"}):
        show, eng, patch = rig_with_fog(tmp_path, **kw)
        assert all(v == 0 for _, v in run(show, patch, 30, 40))


def test_blackout_and_kill_stop_fog(tmp_path):
    show, eng, patch = rig_with_fog(tmp_path)
    run(show, patch, 31, 33)
    assert fog_byte(show, patch) > 0
    eng.settings.blackout = True
    show.compute(now=33.1)
    assert fog_byte(show, patch) == 0
    eng.settings.blackout = False
    show.compute(now=33.2)
    assert fog_byte(show, patch) == 0                  # the burst was cut, not paused
    eng.fog_now()
    show.compute(now=33.3)
    assert fog_byte(show, patch) > 0
    show.killed = True
    show.compute(now=33.4)
    assert fog_byte(show, patch) == 0


def test_fog_is_not_tied_to_light_level(tmp_path):
    show, eng, patch = rig_with_fog(tmp_path)
    show.master = 0.0
    run(show, patch, 31, 33)
    assert fog_byte(show, patch) > 0


def test_arming_is_never_saved(tmp_path):
    path = tmp_path / "settings.json"
    Settings(fog=True).save(path)
    assert Settings.load(path).fog is False


# ---- hazers: a thin steady haze, not fog bursts ----
HAZER = {"name": "Test hazer", "categories": ["Hazer"], "availableChannels": {
    "Haze": {"capability": {"type": "Fog"}}, "Output": {"capability": {"type": "Intensity"}}},
    "modes": [{"name": "2ch", "channels": ["Haze", "Output"]}]}


def rig_with_haze(tmp_path, **settings):
    lib = ProfileLibrary()
    lib.add("test-hazer", HAZER, tmp_path / "profiles")
    patch = Patch.load(RIG)
    patch.fixtures.append(PatchedFixture("haze1", "Hazer", "test-hazer", "2ch", 1, 500))
    eng = LiveEngine({"xdj": Clock(HARD)}, Settings(energy="auto", music="xdj", **settings), seed=1)
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    return show, eng


def haze_byte(show):
    show.compute(now=10.0)
    return show.frames[1][499]


def test_hazer_is_its_own_hazard_not_fog(tmp_path):
    lib = ProfileLibrary()
    lib.add("test-hazer", HAZER, tmp_path / "profiles")
    p = lib.get("test-hazer")
    assert p.hazard == "haze" and p.kind == "hazer"
    assert [c.role for c in p.mode("2ch").channels] == ["haze", "haze"]


def test_hazer_off_at_launch_and_never_follows_light_level(tmp_path):
    show, eng = rig_with_haze(tmp_path)
    assert haze_byte(show) == 0 and show.frames[1][500] == 0


def test_hazer_steady_at_its_level_with_no_bursts(tmp_path):
    show, eng = rig_with_haze(tmp_path, haze=True, haze_level=0.3)
    seen = set()
    for t in range(0, 600):
        show.compute(now=t * 0.5)     # five minutes, across drops: no cooldown, no cap
        seen.add(show.frames[1][499])
    assert seen == {round(0.3 * 255)}
    assert not eng.fog.armed


def test_hazer_stops_on_kill_and_off_switch(tmp_path):
    show, eng = rig_with_haze(tmp_path, haze=True, haze_level=0.5)
    assert haze_byte(show) > 0
    show.killed = True
    assert haze_byte(show) == 0
    show.killed = False
    eng.settings.haze = False
    assert haze_byte(show) == 0


def test_haze_does_not_arm_or_loosen_fog(tmp_path):
    show, eng = rig_with_haze(tmp_path, haze=True)
    haze_byte(show)
    assert eng.fog.armed is False and eng.fog.level(10.0) == 0.0


def test_haze_controls_clamp_and_stay_off_by_default(tmp_path):
    from beatwash.controls import change_engine
    show, eng = rig_with_haze(tmp_path)
    assert eng.settings.haze is False and "haze" not in Settings.SAVED
    change_engine(eng, {"haze": True, "haze_level": 7})
    assert eng.settings.haze is True and eng.settings.haze_level == 1.0
    change_engine(eng, {"haze_level": -2})
    assert eng.settings.haze_level == 0.0
