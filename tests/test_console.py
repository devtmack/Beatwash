"""The iPad console: group faders, colour override, and holds that let go when a tablet drops."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.console import HOLD_TIMEOUT_S, ConsoleHub
from beatwash.controls import change_engine
from beatwash.engine.core import LiveEngine
from beatwash.engine.music import SimMusic
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.remote import RemoteAccess
from beatwash.server import create_app
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def make(seed=1):
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, seed=seed)
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)
    return eng, show


def test_group_fader_scales_only_that_group():
    eng, show = make()
    show.compute(now=20.0)
    base = {k: s.intensity for k, s in eng.last_out.items()}
    change_engine(eng, {"groups": {"PARs": 0.0}})
    show.compute(now=20.0)
    assert all(eng.last_out[f].intensity == 0 for f in ("par-1", "par-2", "par-3", "par-4"))
    assert eng.last_out["bar-1"].intensity == pytest.approx(base["bar-1"])
    change_engine(eng, {"groups": {"PARs": 1.0}})
    assert eng.settings.groups == {}


def test_group_flash_is_white_on_that_group_only():
    eng, show = make()
    change_engine(eng, {"flash_groups": ["Bars"], "groups": {"Bars": 0.0}})
    show.compute(now=20.0)
    assert eng.last_out["bar-1"].intensity == 1.0 and eng.last_out["bar-1"].color == (1.0, 1.0, 1.0)


def test_colour_override_replaces_the_look():
    eng, show = make()
    change_engine(eng, {"color": "#FF0000"})
    assert eng.settings.color == "#ff0000"
    assert eng.palette(eng.music)[0] == (1.0, 0.0, 0.0)
    change_engine(eng, {"color": ""})
    assert eng.palette(eng.music)[0] != (1.0, 0.0, 0.0)
    with pytest.raises(ValueError):
        change_engine(eng, {"color": "red"})


def test_holds_are_shared_and_released_on_leave():
    eng, _ = make()
    hub = ConsoleHub(eng)
    a, b = hub.join("a", now=0), hub.join("b", now=0)
    hub.hold(a.id, "flash", True)
    hub.hold(b.id, "flash", True)
    hub.hold(a.id, "flash", False)
    assert eng.settings.flash            # b still holds it
    hub.leave(b.id)
    assert not eng.settings.flash
    hub.hold(a.id, "group:PARs", True)
    assert eng.settings.flash_groups == ["PARs"]
    hub.leave(a.id)
    assert eng.settings.flash_groups == []
    with pytest.raises(ValueError):
        hub.hold(a.id, "kill", True)


def test_silent_tablet_lets_go():
    eng, _ = make()
    hub = ConsoleHub(eng)
    a = hub.join("a", now=100.0)
    hub.hold(a.id, "strobe", True)
    hub.sweep(now=100.0 + HOLD_TIMEOUT_S / 2)
    assert eng.settings.strobe
    hub.sweep(now=100.0 + HOLD_TIMEOUT_S + 0.1)
    assert not eng.settings.strobe


def test_console_socket_round_trip(tmp_path):
    eng, show = make()
    show.compute(now=20.0)
    app = create_app(show, tmp_path / "profiles", engine=eng,
                     remote=RemoteAccess(tmp_path / "r.json", announce=False))
    c = TestClient(app)
    assert c.get("/console").status_code == 200
    with c.websocket_connect("/ws/console") as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello" and "Acid" in hello["looks"] and hello["colours"]
        ws.send_json({"t": "set", "seq": 1, "data": {"look": "Acid", "groups": {"Bars": 0.5}}})
        ws.send_json({"t": "hold", "seq": 2, "key": "flash", "on": True})
        ws.send_json({"t": "set", "seq": 3, "data": {"look": "Nope"}})
        ws.send_json({"t": "ping", "c": 42})
        acks, pong, state = {}, None, None
        for _ in range(50):
            m = ws.receive_json()
            if m["t"] == "ack":
                acks[m["seq"]] = m
            elif m["t"] == "pong":
                pong = m
            elif m["t"] == "state":
                state = m
            if len(acks) == 3 and pong and state:
                break
        assert acks[1]["ok"] and acks[2]["ok"] and not acks[3]["ok"]
        assert pong["c"] == 42
        assert state["clients"]["count"] == 1 and {g["name"] for g in state["groups"]} == {"PARs", "Bars"}
        assert eng.settings.look == "Acid" and eng.settings.groups == {"Bars": 0.5} and eng.settings.flash
    assert not eng.settings.flash          # the tablet went away, so its flash let go


def test_console_refuses_tablets_until_allowed(tmp_path):
    eng, show = make()
    app = create_app(show, tmp_path / "profiles", engine=eng,
                     remote=RemoteAccess(tmp_path / "r.json", announce=False))
    try:
        ipad = TestClient(app, client=("192.168.8.20", 50000))
    except TypeError:
        pytest.skip("this Starlette can't set the client address")
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with ipad.websocket_connect("/ws/console") as ws:
            ws.receive_json()
