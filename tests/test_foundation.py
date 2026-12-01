import json
import time

import pytest
import serial

from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.outputs import ArtNetOutput, FakeOutput, OpenDmxOutput
from beatwash.outputs.artnet import artdmx_packet
from beatwash.patch import Patch, PatchedFixture
from beatwash.render import LightState, render_mode
from beatwash.show import Show, TestPattern as Pattern
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


@pytest.fixture
def lib():
    return ProfileLibrary()


def test_builtin_profiles_load(lib):
    assert not lib.errors
    par = lib.get("shehds-par-7x18-rgbwauv").mode("10ch")
    assert [c.role for c in par.channels] == [
        "intensity", "red", "green", "blue", "white", "amber", "uv", "strobe", "program", "program_speed"]
    bar = lib.get("endyshow-bar-9x4-rgbw")
    assert bar.mode("8ch").footprint == 8 and bar.mode("4ch").footprint == 4


def test_par_render_red_full(lib):
    mode = lib.get("shehds-par-7x18-rgbwauv").mode("10ch")
    out = render_mode(mode, LightState(intensity=1.0, color=(1, 0, 0)))
    assert list(out) == [255, 255, 0, 0, 0, 0, 0, 0, 0, 0]


def test_white_is_pulled_to_white_emitter(lib):
    mode = lib.get("shehds-par-7x18-rgbwauv").mode("10ch")
    out = render_mode(mode, LightState(intensity=0.5, color=(1, 1, 1)))
    assert out[0] == 128 and list(out[1:4]) == [0, 0, 0] and out[4] == 255


def test_four_channel_bar_folds_level_into_color(lib):
    mode = lib.get("endyshow-bar-9x4-rgbw").mode("4ch")
    out = render_mode(mode, LightState(intensity=0.5, color=(0, 0, 1)))
    assert list(out) == [0, 0, 128, 0]


def test_strobe_open_when_not_strobing(lib):
    mode = lib.get("endyshow-bar-9x4-rgbw").mode("8ch")
    assert render_mode(mode, LightState(intensity=1))[5] == 0
    fast = render_mode(mode, LightState(intensity=1, strobe_hz=20))[5]
    slow = render_mode(mode, LightState(intensity=1, strobe_hz=1))[5]
    assert fast > slow   # bar strobe runs slow to fast


def test_rig_patch_is_valid_and_places_bytes(lib):
    patch = Patch.load(RIG)
    assert patch.validate(lib) == []
    assert [f.name for f in patch.ordered()] == ["PAR 1", "PAR 2", "Bar 1", "Bar 2", "PAR 3", "PAR 4"]
    vals = {"bar-2": bytes([9, 8, 7, 6, 5, 4, 3, 2])}
    frame = patch.place(lib, vals)[1]
    assert len(frame) == 512 and list(frame[48:56]) == [9, 8, 7, 6, 5, 4, 3, 2]


def test_overlap_and_range_detected(lib):
    patch = Patch([
        PatchedFixture("a", "A", "shehds-par-7x18-rgbwauv", "10ch", 1, 1),
        PatchedFixture("b", "B", "shehds-par-7x18-rgbwauv", "10ch", 1, 5),
        PatchedFixture("c", "C", "shehds-par-7x18-rgbwauv", "10ch", 1, 505),
        PatchedFixture("d", "D", "shehds-par-7x18-rgbwauv", "10ch", 2, 5),
    ])
    msgs = [i.message for i in patch.validate(lib)]
    assert any("overlaps a" in m for m in msgs)
    assert any("don't fit" in m for m in msgs)
    assert not any(i.fixture_id == "d" for i in patch.validate(lib))   # other universe is fine


def test_next_free_address(lib):
    patch = Patch.load(RIG)
    assert patch.next_free_address(lib, 10) == 57


def test_ofl_style_import(tmp_path, lib):
    data = {"name": "Test Laser", "availableChannels": {
        "Mode": {"capability": {"type": "Generic"}},
        "Pan": {"capability": {"type": "Pan"}}, "Fog": {"capability": {"type": "Fog"}}},
        "modes": [{"name": "3ch", "channels": ["Mode", "Pan", None]}]}
    p = lib.add("test-laser", data, tmp_path)
    assert [c.role for c in p.mode().channels] == ["generic", "pan", "generic"]
    assert (tmp_path / "test-laser.json").exists()


def test_show_test_pattern_steps_left_to_right(lib):
    patch = Patch.load(RIG)
    out = FakeOutput()
    show = Show(patch, lib, [out])
    tp = Pattern()
    show.set_source(tp)
    frames = show.compute(now=tp.started + 0.1)        # PAR 1 red
    assert frames[1][0:2] == bytes([255, 255])
    frames = show.compute(now=tp.started + 4.1)        # PAR 2 red
    assert frames[1][0] == 0 and frames[1][10:12] == bytes([255, 255])
    frames = show.compute(now=tp.started + 8.1)        # Bar 1 (address 41) red
    assert frames[1][40:42] == bytes([255, 255])


def test_kill_blacks_out(lib):
    show = Show(Patch.load(RIG), lib, [FakeOutput()])
    tp = Pattern(); show.set_source(tp)
    show.killed = True
    assert not any(show.compute(now=tp.started + 25)[1])


def test_opendmx_writes_start_code_and_frame():
    written = []

    class FakeSerial:
        break_condition = False

        def __init__(self, port):
            self.breaks = 0

        def write(self, data):
            written.append(bytes(data))

        def flush(self):
            pass

        def close(self):
            pass

    out = OpenDmxOutput(port="FAKE", serial_factory=FakeSerial, rate_hz=200)
    out.send({1: bytes([1, 2, 3])})
    out.start()
    time.sleep(0.1)
    out.stop()
    assert b"\x00\x01\x02\x03" + bytes(509) in written
    assert written[-1] == bytes(513)


def test_opendmx_reports_missing_cable():
    def boom(port):
        raise serial.SerialException("could not open port 'COM9'")
    out = OpenDmxOutput(port="COM9", serial_factory=boom)
    out.start(); time.sleep(0.1); out.stop()
    assert not out.connected and "COM9" in out.stats.last_error


def test_artnet_packet_layout():
    pkt = artdmx_packet(0, bytes([1, 2, 3]), 7)
    assert pkt[:8] == b"Art-Net\x00" and pkt[8:10] == b"\x00\x50"
    assert pkt[12] == 7 and pkt[16:18] == b"\x00\x04" and pkt[18:21] == b"\x01\x02\x03"
