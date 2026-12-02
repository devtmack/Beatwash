"""The console's XY pad: a finger on it points every moving head, never below the tilt
floor; lifting it, a dropped or silent tablet, or Kill hands the heads back to the music."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.console import HOLD_TIMEOUT_S, ConsoleHub
from beatwash.engine.core import TILT_MIN, xy_pan_tilt
from beatwash.remote import RemoteAccess
from beatwash.server import create_app

from test_aim import SHAPE, beam, close, engine_show, head, settle
from test_console import make


def test_pad_maps_up_from_the_tilt_floor():
    assert xy_pan_tilt(None) is None
    assert xy_pan_tilt((0.0, 0.0)) == (0.0, TILT_MIN)
    assert xy_pan_tilt((1.0, 1.0)) == (1.0, 1.0)
    assert xy_pan_tilt((-3.0, 9.0)) == (0.0, 1.0)


def test_hub_last_touch_wins_and_lifting_lets_go():
    eng, _ = make()
    hub = ConsoleHub(eng)
    a, b = hub.join("a", now=0), hub.join("b", now=0)
    hub.xy(a.id, 0.2, 0.3, now=1.0)
    assert eng.settings.xy == (0.2, 0.3)
    hub.xy(b.id, 0.9, 0.1, now=2.0)
    assert eng.settings.xy == (0.9, 0.1)
    hub.xy(b.id, now=3.0)
    assert eng.settings.xy == (0.2, 0.3), "a's finger is still on the pad"
    hub.xy(a.id, now=4.0)
    assert eng.settings.xy is None
    hub.xy(a.id, 5.0, -1.0, now=5.0)
    assert eng.settings.xy == (1.0, 0.0)
    with pytest.raises(ValueError):
        hub.xy(a.id, "left", 0.5)
    with pytest.raises(ValueError):
        hub.xy(a.id, float("nan"), 0.5)
    assert hub.describe(a.id)["xy"] and not hub.describe(b.id)["xy"]


def test_a_dropped_or_silent_tablet_lets_go():
    eng, _ = make()
    hub = ConsoleHub(eng)
    a = hub.join("a", now=100.0)
    hub.xy(a.id, 0.5, 0.5)
    hub.leave(a.id)
    assert eng.settings.xy is None
    b = hub.join("b", now=100.0)
    hub.xy(b.id, 0.5, 0.5)
    hub.sweep(now=100.0 + HOLD_TIMEOUT_S / 2)
    assert eng.settings.xy == (0.5, 0.5)
    hub.sweep(now=100.0 + HOLD_TIMEOUT_S + 0.1)
    assert eng.settings.xy is None


def test_heads_follow_the_pad_and_go_back_to_the_music_on_release():
    show, eng = engine_show([head(), head(id="m2", x=0.8, point_at="DJ")])
    auto = {k: (s.pan, s.tilt) for k, s in settle(show).items()}
    eng.settings.xy = (0.1, 0.0)
    held = settle(show, 20.0)
    for st in held.values():
        assert st.pan == pytest.approx(0.1, abs=0.01) and st.tilt == pytest.approx(TILT_MIN, abs=0.01)
    eng.settings.xy = None
    back = settle(show, 30.0)
    ref_show, _ = engine_show([head(), head(id="m2", x=0.8, point_at="DJ")])
    for t0 in (10.0, 20.0, 30.0):         # the same timeline, never touching the pad
        ref = settle(ref_show, t0)
    assert (back["m1"].pan, back["m1"].tilt) == pytest.approx((ref["m1"].pan, ref["m1"].tilt), abs=1e-3), \
        "the music's shape, as if the pad was never touched"
    # The pointed head is on the DJ again (a 540 degree head may take another way round to get there).
    f = show.patch.fixtures[1]
    assert close(beam(f, SHAPE, back["m2"].pan, back["m2"].tilt), beam(f, SHAPE, *auto["m2"]), 1e-2)

def app_for(show, eng, tmp_path):
    return TestClient(create_app(show, tmp_path / "profiles", engine=eng,
                                 remote=RemoteAccess(tmp_path / "r.json", announce=False)))


def states(ws, until):
    for _ in range(80):
        m = ws.receive_json()
        if until(m):
            return m
    raise AssertionError("never came")


def test_console_shows_the_pad_only_with_movers(tmp_path):
    eng, show = make()
    show.compute(now=20.0)
    with app_for(show, eng, tmp_path).websocket_connect("/ws/console") as ws:
        assert states(ws, lambda m: m["t"] == "state")["movers"] is False
    show, eng = engine_show([head()])
    show.compute(now=20.0)
    with app_for(show, eng, Path(tmp_path, "b")).websocket_connect("/ws/console") as ws:
        assert states(ws, lambda m: m["t"] == "state")["movers"] is True


def test_console_pad_round_trip_and_kill_wins(tmp_path):
    show, eng = engine_show([head()])
    show.compute(now=20.0)
    with app_for(show, eng, tmp_path).websocket_connect("/ws/console") as ws:
        ws.send_json({"t": "xy", "seq": 1, "x": 0.25, "y": 0.75})
        assert states(ws, lambda m: m["t"] == "ack" and m["seq"] == 1)["ok"]
        assert eng.settings.xy == (0.25, 0.75)
        ws.send_json({"t": "xy", "seq": 2, "on": False})
        assert states(ws, lambda m: m["t"] == "ack" and m["seq"] == 2)["ok"]
        assert eng.settings.xy is None
        ws.send_json({"t": "xy", "seq": 3, "x": 0.5, "y": 0.5})
        states(ws, lambda m: m["t"] == "ack" and m["seq"] == 3)
        ws.send_json({"t": "kill", "seq": 4})
        states(ws, lambda m: m["t"] == "ack" and m["seq"] == 4)
        assert show.killed and eng.settings.xy is None, "Kill lets go of the pad"
        ws.send_json({"t": "xy", "seq": 5, "x": 0.5, "y": 0.5})
        assert not states(ws, lambda m: m["t"] == "ack" and m["seq"] == 5)["ok"]
        assert eng.settings.xy is None
    assert eng.settings.xy is None


def test_a_head_with_a_laser_ignores_the_pad_until_lasers_are_armed():
    show, eng = engine_show([head(id="l1", profile="laser-spot"), head(id="m1", x=0.8)])
    eng.settings.xy = (0.1, 0.0)
    st = settle(show, 20.0)
    assert st["m1"].pan == pytest.approx(0.1, abs=0.01)          # a plain head follows the pad
    assert abs(st["l1"].pan - 0.1) > 0.02 or abs(st["l1"].tilt - TILT_MIN) > 0.02
    eng.settings.laser = True
    st = settle(show, 30.0)
    assert st["l1"].pan == pytest.approx(0.1, abs=0.01)          # armed: it follows too
