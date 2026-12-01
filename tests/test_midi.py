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
        self.outputs = {}

    def names(self):
        return list(self.devices)

    def open(self, name):
        return self.devices[name]

    def open_feedback(self, name):
        return self.outputs.get(name)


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


PRESET_IDS = [
    "akai-apc-mini", "akai-apc-mini-mk2", "akai-apc40-mkii",
    "novation-launchpad-mini-mk3", "novation-launchpad-x", "generic-8-fader-16-pad",
]


def message_for(key, press=True):
    kind, channel, number = key.split(":")
    ch, num = int(channel) - 1, int(number)
    return note(num, 127 if press else 0, ch) if kind == "note" else cc(num, 64 if press else 0, ch)


@pytest.mark.parametrize("preset_id", PRESET_IDS)
def test_each_preset_controls_the_simulated_show(tmp_path, preset_id):
    show, eng, midi, port, _ = setup(tmp_path)
    show.set_source(eng)
    from beatwash.cues import CueEngine, clean_cue
    eng.manual = CueEngine()
    eng.manual.cues["c"] = clean_cue({"id": "c", "name": "C", "fade": 0, "states": {}})
    for n in range(1, 9):
        eng.manual.configure(n, {"cues": ["c"]})
    assert set(midi.presets) == set(PRESET_IDS)
    midi.set_preset("APC mini", preset_id)
    preset = midi.presets[preset_id]

    for bindings, shift in ((preset.controls, None), (preset.shifted, preset.shift)):
        if shift:
            send(midi, port, message_for(shift))
        for key, binding in bindings.items():
            action, _, value = binding.action.partition(":")
            eng.scene = object()
            send(midi, port, message_for(key))
            assert midi.last["action"] == binding.action
            if action in {"look", "energy", "speed"}:
                assert getattr(eng.settings, action) == (float(value) if action == "speed" else value)
            elif action in {"flash", "strobe", "hold", "blackout"}:
                assert getattr(eng.settings, action)
            elif action == "next_scene":
                assert eng.scene is None
            elif action == "pb":
                n, what = value.split(":")
                if what == "fader":
                    assert eng.manual.pb(n).fader == pytest.approx(64 / 127)
                else:
                    assert eng.manual.is_active(n) == (what == "go")
            elif action == "kill":
                assert show.killed and all(not any(frame) for frame in show.compute().values())
                send(midi, port, message_for(key))  # accidental double press cannot restore
                assert show.killed
                show.killed = False
            else:
                level = binding.level if binding.level is not None else 64 / 127
                if action == "master":
                    assert show.master == pytest.approx(level)
                elif action == "group":
                    assert eng.settings.groups.get(value, 1) == pytest.approx(level, abs=0.001)
                else:
                    pytest.fail(f"Unexpected preset action {binding.action}")
            send(midi, port, message_for(key, False))
            if action in {"flash", "strobe"}:
                assert not getattr(eng.settings, action)
        if shift:
            send(midi, port, message_for(shift, False))
    assert not eng.settings.fog and not eng.settings.laser


def test_preset_is_per_input_and_custom_learn_wins(tmp_path):
    show, eng, midi, port, backend = setup(tmp_path)
    backend.devices["Other"] = other = FakePort()
    midi.scan()
    midi.set_preset("APC mini", "akai-apc-mini")
    send(midi, other, note(56))
    assert midi.last["action"] == ""
    midi.learn("blackout")
    send(midi, port, note(56), note(56, 0), note(56))
    assert eng.settings.blackout and midi.last["action"] == "blackout"

    midi.learn("hold")
    send(midi, port, note(89))
    assert show.killed and midi.learning == "hold"
    reloaded = Midi(show, eng, midi.path, backend=backend)
    assert reloaded.selected == {"APC mini": "akai-apc-mini"}
    assert reloaded.mapping == {"note:1:56": "blackout"}
    reloaded.scan()
    reloaded.set_preset("APC mini", "")
    assert reloaded.selected == {}
    assert reloaded.mapping == {"note:1:56": "blackout"}


def test_preset_kill_overrides_a_conflicting_old_mapping(tmp_path):
    show, _, midi, port, _ = setup(tmp_path)
    midi.learn("hold")
    send(midi, port, note(89))
    midi.set_preset("APC mini", "akai-apc-mini")
    send(midi, port, note(89))
    assert show.killed
    assert midi.mapping["note:1:89"] == "hold"


@pytest.mark.parametrize("preset_id", PRESET_IDS[:-1])
def test_feedback_follows_engine_and_reconnects(tmp_path, preset_id):
    t = [0.0]
    show, eng, midi, _, backend = setup(tmp_path, clock=lambda: t[0])
    class Output:
        def __init__(self):
            self.messages = []
            self.closed = False

        def send(self, message):
            self.messages.append(message)

        def close(self):
            self.closed = True

    backend.outputs["APC mini"] = output = Output()
    midi.set_preset("APC mini", preset_id)
    preset = midi.presets[preset_id]
    if preset.setup:
        assert output.messages[0] == mido.Message("sysex", data=preset.setup)
    key = next(k for k, b in preset.controls.items() if b.action == "look:Sunset")
    channel, velocity = preset.leds[key]
    number = int(key.split(":")[-1])
    eng.settings.look = "Sunset"  # a change from the web console also lights the pad
    midi.poll()
    assert note(number, velocity, channel - 1) in output.messages
    output.messages.clear()
    t[0] += 0.1
    midi.poll()
    assert output.messages == []
    eng.settings.look = "Ice"
    t[0] += 0.1
    midi.poll()
    assert note(number, 0, channel - 1) in output.messages
    flash = next(k for k, b in preset.controls.items() if b.action == "flash")
    send(midi, backend.devices["APC mini"], message_for(flash))
    assert eng.settings.flash
    backend.devices.pop("APC mini")
    midi.scan()
    assert output.closed and not eng.settings.flash
    if preset.reset:
        assert output.messages[-1] == mido.Message("sysex", data=preset.reset)
    backend.devices["APC mini"] = FakePort()
    backend.outputs["APC mini"] = new_output = Output()
    midi.scan()
    t[0] += 0.1
    midi.poll()
    assert new_output.messages


def test_preset_picker_api(tmp_path):
    show, eng, midi, _, _ = setup(tmp_path)
    client = TestClient(create_app(show, tmp_path / "p", engine=eng, midi=midi))
    assert 'id="midi-preset"' in client.get("/midi").text
    assert client.put("/api/midi/preset", json={"port": "Other", "preset": PRESET_IDS[0]}).status_code == 400
    assert client.put("/api/midi/preset", json={"port": "APC mini", "preset": "bad"}).status_code == 400
    data = client.put("/api/midi/preset", json={"port": "APC mini", "preset": PRESET_IDS[0]}).json()
    assert data["selected_presets"] == {"APC mini": PRESET_IDS[0]}
    assert {preset["id"] for preset in data["presets"]} == set(PRESET_IDS)
