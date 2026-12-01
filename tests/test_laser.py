"""Lasers: off unless armed with a confirmation, on only in drops, never aimed."""

from pathlib import Path

from fastapi.testclient import TestClient

from beatwash.engine.core import LiveEngine, Settings
from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.laser import laser_control, laser_values
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.safety import LaserGuard
from beatwash.show import Show
from tests.test_fog import HARD, SOFT, Clock

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def caps(*rs):
    return {"capabilities": [{"dmxRange": [lo, hi], "type": "Effect", "effectName": name} for lo, hi, name in rs]}


LASER = {"name": "Test laser", "categories": ["Laser"], "availableChannels": {
    "Mode": caps((0, 49, "Laser off"), (50, 99, "Sound mode"), (100, 149, "Automatic mode"), (150, 255, "DMX mode")),
    "Pattern": caps((0, 127, "Circle"), (128, 255, "Line")),
    "Tilt": {"capability": {"type": "Tilt", "angleStart": "-45deg", "angleEnd": "45deg"}}},
    "modes": [{"name": "3ch", "channels": ["Mode", "Pattern", "Tilt"]}]}
NO_MODES = {"name": "Odd laser", "categories": ["Laser"], "availableChannels": {
    "Pattern": caps((0, 127, "Circle"), (128, 255, "Line"))}, "modes": [{"name": "1ch", "channels": ["Pattern"]}]}


def test_finds_off_and_sound_values():
    m = parse_profile("l", LASER).mode("3ch")
    ctl = laser_control(m)
    assert ctl and ctl.index == 0 and ctl.off == 0 and 50 <= ctl.on <= 99
    assert laser_values(m, False) == bytes(3)
    on = laser_values(m, True)
    assert 50 <= on[0] <= 99 and on[1:] == b"\x00\x00"       # never aimed or patterned


def test_laser_without_modes_never_turns_on():
    m = parse_profile("o", NO_MODES).mode("1ch")
    assert laser_control(m) is None and laser_values(m, True) == bytes(1)


def test_arming_lapses():
    g = LaserGuard(max_s=100)
    assert not g.armed(0)
    g.arm(True, 0)
    assert g.armed(99) and not g.armed(100)


def rig(tmp_path, track=HARD, energy="auto", armed=True):
    lib = ProfileLibrary()
    lib.add("test-laser", LASER, tmp_path / "profiles")
    patch = Patch.load(RIG)
    patch.fixtures.append(PatchedFixture("las1", "Laser", "test-laser", "3ch", 1, 480))
    eng = LiveEngine({"xdj": Clock(track)}, Settings(energy=energy, music="xdj", laser=armed), seed=1)
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(eng)
    return show, eng


def mode_byte(show, t):
    show.compute(now=t)
    return show.frames[1][479]


def test_only_in_drops_when_armed(tmp_path):
    show, eng = rig(tmp_path)
    assert mode_byte(show, 10) == 0           # groove
    assert 50 <= mode_byte(show, 40) <= 99    # drop (beats 64-128 = 32-64 s)
    assert mode_byte(show, 70) == 0           # break
    show, eng = rig(tmp_path, armed=False)
    assert mode_byte(show, 40) == 0


def test_soft_tracks_chill_blackout_kill_master(tmp_path):
    for kw in ({"track": SOFT}, {"energy": "chill"}):
        show, eng = rig(tmp_path, **kw)
        assert mode_byte(show, 40) == 0
    show, eng = rig(tmp_path)
    eng.settings.blackout = True
    assert mode_byte(show, 40) == 0
    eng.settings.blackout = False
    show.master = 0.0
    assert mode_byte(show, 40) == 0
    show.master = 1.0
    show.killed = True
    assert mode_byte(show, 40) == 0


def test_server_needs_the_confirmation(tmp_path):
    from beatwash.server import create_app
    show, eng = rig(tmp_path, armed=False)
    c = TestClient(create_app(show, tmp_path / "profiles", engine=eng))
    assert c.post("/api/engine", json={"laser": True}).status_code == 400
    assert not eng.settings.laser
    assert c.post("/api/engine", json={"laser": True, "confirm_above_heads": True}).json()["settings"]["laser"]
    lasers = c.get("/api/state").json()["lasers"]
    assert lasers == [{"id": "las1", "name": "Laser", "ok": True, "detail": "Mode: Sound mode", "index": 0, "off": 0}]


def test_arming_is_never_saved(tmp_path):
    path = tmp_path / "s.json"
    Settings(laser=True).save(path)
    assert Settings.load(path).laser is False
