"""MIDI controllers: learn, pads, faders, hot-plug, and no hazard arming from MIDI."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

mido = pytest.importorskip("mido")

from beatwash.engine.core import LiveEngine, Settings  # noqa: E402
from beatwash.fixtures import ProfileLibrary  # noqa: E402
from beatwash.midi import Midi, actions, key_name, to_event  # noqa: E402
from beatwash.outputs import FakeOutput  # noqa: E402
from beatwash.patch import Patch  # noqa: E402
from beatwash.server import create_app  # noqa: E402
from beatwash.show import Show  # noqa: E402

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


class FakePort:
    def __init__(self):
        self.queue, self.closed = [], False

    def iter_pending(self):
        q, self.queue = self.queue, []
        return iter(q)

    def close(self):
        self.closed = True


class FakeBackend:
    def __init__(self):
        self.devices = {}

    def names(self):
        return list(self.devices)

    def open(self, name):
        return self.devices[name]


def setup(tmp_path, clock=None):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    eng = LiveEngine({}, Settings(), seed=1)
    be = FakeBackend()
    be.devices["APC mini"] = FakePort()
    kw = {"clock": clock} if clock else {}
    m = Midi(show, eng, tmp_path / "midi.json", backend=be, **kw)
    m.scan()
    return show, eng, m, be.devices["APC mini"], be


def send(m, port, *msgs):
    port.queue.extend(msgs)
    m.poll()


def note(n, vel=127, ch=0):
    return mido.Message("note_on", note=n, velocity=vel, channel=ch)


def cc(c, v, ch=0):
    return mido.Message("control_change", control=c, value=v, channel=ch)


def test_learn_then_pad_toggles(tmp_path):
    show, eng, m, port, _ = setup(tmp_path)
    m.learn("blackout")
    send(m, port, note(36))
    assert m.mapping == {"note:1:36": "blackout"} and m.learning is None
    assert not eng.settings.blackout                     # the learning press doesn't fire
    send(m, port, note(36), note(36, 0))
    assert eng.settings.blackout
    send(m, port, note(36), note(36, 0))
    assert not eng.settings.blackout


def test_momentary_flash_follows_the_pad(tmp_path):
    show, eng, m, port, _ = setup(tmp_path)
    m.learn("flash")
    send(m, port, note(40))
    send(m, port, note(40))
    assert eng.settings.flash
    send(m, port, mido.Message("note_off", note=40))
    assert not eng.settings.flash


def test_fader_drives_master_and_selects_work(tmp_path):
    show, eng, m, port, _ = setup(tmp_path)
    m.learn("master")
    send(m, port, cc(56, 10))
    send(m, port, cc(56, 64))
    assert abs(show.master - 64 / 127) < 1e-6
    m.learn("energy:chill")
    send(m, port, note(1))
    send(m, port, note(1))
    assert eng.settings.energy == "chill"
    m.learn("speed:2")
    send(m, port, cc(20, 127))                           # a button that sends CC
    send(m, port, cc(20, 127), cc(20, 0))
    assert eng.settings.speed == 2.0
    m.learn("kill")
    send(m, port, note(7))
    send(m, port, note(7))
    assert show.killed


def test_no_hazard_arming_on_midi():
    ids = {a.id for a in actions()}
    assert "fog_now" in ids
    assert not ids & {"fog", "laser", "laser_arm", "fog_arm"}


def test_mappings_are_saved(tmp_path):
    show, eng, m, port, _ = setup(tmp_path)
    m.learn("hold")
    send(m, port, note(50))
    again = Midi(show, eng, tmp_path / "midi.json", backend=FakeBackend())
    assert again.mapping == {"note:1:50": "hold"}
    again.unmap("note:1:50")
    assert Midi(show, eng, tmp_path / "midi.json", backend=FakeBackend()).mapping == {}


def test_learning_times_out(tmp_path):
    t = [0.0]
    show, eng, m, port, _ = setup(tmp_path, clock=lambda: t[0])
    m.learn("hold")
    t[0] = 20.0
    send(m, port, note(3))
    assert m.mapping == {} and m.learning is None


def test_hot_plug(tmp_path):
    show, eng, m, port, be = setup(tmp_path)
    assert list(m.ports) == ["APC mini"]
    be.devices.pop("APC mini")
    m.scan()
    assert m.ports == {} and port.closed
    be.devices["Launchpad"] = FakePort()
    m.scan()
    assert list(m.ports) == ["Launchpad"]


def test_event_parsing_and_names():
    assert to_event(note(36, 0)).press is False
    assert to_event(cc(7, 127, ch=2)).key == "cc:3:7"
    assert key_name("note:1:36") == "Pad C2 (note 36, ch 1)"


def test_api(tmp_path):
    show, eng, m, port, _ = setup(tmp_path)
    c = TestClient(create_app(show, tmp_path / "p", engine=eng, midi=m))
    assert c.post("/api/midi/learn", json={"action": "nope"}).status_code == 400
    r = c.post("/api/midi/learn", json={"action": "next_scene"}).json()
    assert r["learning"] == "next_scene" and r["ports"] == ["APC mini"]
    send(m, port, note(9))
    r = c.get("/api/midi").json()
    assert r["mapping"][0]["action"] == "next_scene" and r["learning"] is None
    assert c.post("/api/midi/clear").json()["mapping"] == []
