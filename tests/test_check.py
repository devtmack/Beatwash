"""The hardware check runs end to end against a fake cable, with scripted answers."""

import re
import threading
import time
from pathlib import Path

import pytest

from beatwash import check
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import OpenDmxOutput, opendmx
from beatwash.outputs.opendmx import FrameTiming, diagnose
from beatwash.patch import Patch
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


class FakeSerial:
    break_condition = False

    def __init__(self, port):
        self.frames = []

    def write(self, data):
        FakeSerial.last = bytes(data)

    def flush(self):
        time.sleep(0.002)

    def close(self):
        pass


def scripted(answers):
    it = iter(answers)
    asked = []

    def ask(q):
        asked.append(q)
        return next(it, "y")
    return ask, asked


def test_cable_and_fixture_walkthrough(monkeypatch):
    out = OpenDmxOutput(port="FAKE", serial_factory=FakeSerial, rate_hz=200)
    show = Show(Patch.load(RIG), ProfileLibrary(), [out])
    src = check.Manual()
    show.set_source(src)
    show.start()
    rep = check.Report()
    try:
        assert check.check_cable(rep, out, wait=0.5, timing_s=0)
        # PAR 2 answered "no" with a note, the rest "yes"
        ask, asked = scripted(["y", "n", "PAR 3 lit instead"] + ["y"] * 20)
        check.check_fixtures(rep, show, src, ask, pause=0.01)
    finally:
        show.stop()
    text = rep.text()
    assert "[PASS] Cable opens and sends DMX" in text
    assert "[FAIL] PAR 2 on its own" in text and "PAR 3 lit instead" in text
    assert len(rep.problems) == 1
    assert sum("from the left" in q for q in asked) == 6


def test_missing_cable_is_reported(monkeypatch):
    monkeypatch.setattr(check, "list_serial_ports", lambda: [])

    def boom(port):
        raise OSError("could not open port")
    out = OpenDmxOutput(port="COM9", serial_factory=boom)
    out.start()
    rep = check.Report()
    try:
        assert not check.check_cable(rep, out, wait=0.3)
    finally:
        out.stop()
    assert any("Cable opens" in p for p in rep.problems)
    assert "  Next: " in rep.text()


def test_yes_accepts_skip():
    ask, _ = scripted(["maybe", "s"])
    assert check.yes(ask, "?") is None


# ---- cable bring-up: finding the cable, timing, replug and soak ----

CABLE = {"device": "COM5", "description": "USB Serial Port", "ftdi": True, "vid": 0x0403, "pid": 0x6001, "chip": "FT232R"}
MOUSE = {"device": "COM3", "description": "Bluetooth link", "ftdi": False, "vid": None, "pid": None, "chip": ""}


@pytest.mark.parametrize("port, error, ports, usb, kw, platform, problem, step", [
    ("COM5", "could not open port 'COM5': PermissionError(13, 'Access is denied.')", [CABLE], True,
     {"qlc_running": True}, "win32", "QLC+ is holding COM5", "Close QLC+"),
    ("COM5", "Access is denied.", [CABLE], True, {"beatwash_running": True}, "win32", "Beatwash is already running", "Close Beatwash"),
    ("COM5", "Access is denied.", [CABLE], True, {}, "win32", "Another program is holding COM5", "Close any other lighting program"),
    ("/dev/ttyUSB0", "[Errno 13] Permission denied", [CABLE], True, {}, "linux", "can't open /dev/ttyUSB0", "dialout"),
    ("COM3", "wrong device", [MOUSE, CABLE], True, {}, "win32", "COM3 isn't the USB-DMX cable (it's Bluetooth link); the cable is COM5",
     "--port COM5"),
    ("COM9", "could not open port", [MOUSE, CABLE], True, {}, "win32", "There is no COM9; the cable is COM5", "without --port"),
    (None, "", [MOUSE], True, {}, "win32", "driver isn't installed", "VCP driver"),
    (None, "", [MOUSE], True, {}, "darwin", "no serial port appeared", "replug"),
    ("COM9", "could not open port", [MOUSE], False, {}, "win32", "There is no COM9, and no USB-DMX cable", "Plug the cable in"),
    (None, "", [], False, {}, "win32", "No USB-DMX cable found", "Device Manager"),
])
def test_every_missing_cable_gets_a_reason_and_a_next_step(monkeypatch, port, error, ports, usb, kw, platform, problem, step):
    monkeypatch.setattr(opendmx.sys, "platform", platform)
    got, next_step = diagnose(port, error, ports, usb=usb, **kw)
    assert problem in got and step in next_step
    assert "\n" not in got + next_step


def test_frame_timing_counts_late_frames_but_not_a_reconnect():
    t = FrameTiming()
    now = 0.0
    for i in range(100):
        now += 0.025 if i != 50 else 0.2          # one frame lost
        t.mark(now, 0.000150, 0.000020, 0.025)
    t.gap_after_reconnect()
    t.mark(now + 3.0, 0.000150, 0.000020, 0.025)  # the cable came back 3 s later
    s = t.summary()
    assert s["frames"] == 101 and s["late"] == 1 and s["max_gap_ms"] == 200.0
    assert s["min_break_us"] == 150 and s["min_mab_us"] == 20
    assert 30 < s["fps"] < 45


def judged(summary):
    rep = check.Report()
    check.judge_timing(rep, summary, 40)
    return rep


GOOD = {"frames": 200, "late": 0, "max_gap_ms": 27.0, "min_break_us": 180, "min_mab_us": 16, "fps": 40.0,
        "jitter_ms": 0.4, "worst_ms": 2.0, "median_break_us": 210, "median_mab_us": 17}


def test_timing_held_against_dmx_limits():
    assert judged(GOOD).step("timing") == "PASS"
    for bad in ({"min_break_us": 60}, {"min_mab_us": 8}, {"fps": 55.0}, {"late": 3}, {"max_gap_ms": 1200.0}):
        rep = judged({**GOOD, **bad})
        assert rep.step("timing") == "FAIL" and len(rep.problems) == 1, bad
    assert judged({"frames": 1, "late": 0, "max_gap_ms": 0}).step("timing") == "FAIL"


def test_the_cable_check_measures_timing_on_a_fake_port():
    out = OpenDmxOutput(port="FAKE", serial_factory=FakeSerial, rate_hz=40)
    out.start()
    rep = check.Report()
    try:
        assert check.check_cable(rep, out, wait=1.0, timing_s=1.0)
    finally:
        out.stop()
    assert rep.step("cable") == "PASS" and rep.step("port") == "PASS"
    assert "Break: shortest" in rep.text() and "Mark after break: shortest" in rep.text()
    assert out.timing.summary()["frames"] >= 3             # a slow CI runner may send far fewer than 40


class Stub:
    def __init__(self, summary):
        self.lost = 0
        self.timing = self
        self._summary = summary

    def reset(self):
        pass

    def summary(self):
        return self._summary


def test_soak_passes_clean_and_fails_on_a_lost_cable():
    rep = check.Report()
    assert check.check_soak(rep, Stub(GOOD), minutes=0.002, tick=0.05)
    assert rep.step("soak") == "PASS" and "0.0 min" in rep.text()
    for bad in ({"late": 1}, {"frames": 0}):
        rep = check.Report()
        assert not check.check_soak(rep, Stub({**GOOD, **bad}), minutes=0.001, tick=0.05)

    class Flaky(Stub):
        @property
        def lost(self):
            return self._n

        @lost.setter
        def lost(self, v):
            self._n = v
    s = Flaky(GOOD)
    threading.Timer(0.03, lambda: setattr(s, "lost", 1)).start()
    rep = check.Report()
    assert not check.check_soak(rep, s, minutes=0.002, tick=0.05)
    assert "cable lost 1 times" in rep.text()


class UnpluggableSerial(FakeSerial):
    unplugged = False

    def __init__(self, port):
        if UnpluggableSerial.unplugged:
            raise OSError("could not open port: device not found")
        super().__init__(port)

    def write(self, data):
        if UnpluggableSerial.unplugged:
            raise OSError("write failed: device disconnected")
        super().write(data)


def test_replug_recovers_and_counts_the_lost_cable():
    out = OpenDmxOutput(port="FAKE", serial_factory=UnpluggableSerial, rate_hz=40)
    show = Show(Patch.load(RIG), ProfileLibrary(), [out])
    src = check.Manual()
    show.set_source(src)
    show.start()

    def ask(q):
        if "Unplug" in q:
            UnpluggableSerial.unplugged = True
            time.sleep(0.3)
            UnpluggableSerial.unplugged = False
            return ""
        return "y"
    rep = check.Report()
    try:
        t = time.monotonic()
        while not (out.connected and out.stats.fps > 20) and time.monotonic() - t < 5:
            time.sleep(0.05)
        check.check_replug(rep, out, show, src, ask)
    finally:
        UnpluggableSerial.unplugged = False
        show.stop()
    assert out.lost >= 1
    assert rep.step("replug") == "PASS", rep.text()
    assert re.search(r"Recovers after a replug: back after [0-9.]+ s", rep.text())


def test_the_table_has_every_step_and_marks_what_did_not_run():
    rep = check.Report()
    rep.result("a", True, step="cable")
    rep.result("b", False, step="timing")
    rep.result("c", True, step="timing")
    rep.result("d", None, step="audio")
    rows = rep.table()
    assert len(rows) == 2 + len(check.STEPS)
    by_key = dict(zip((k for k, _ in check.STEPS), rows[2:], strict=True))
    assert by_key["cable"].endswith("PASS") and by_key["timing"].endswith("FAIL")
    assert by_key["audio"].endswith("SKIP") and by_key["xdj"].endswith("not run")


def test_bringup_checklist_matches_the_steps_the_check_prints():
    md = (Path(__file__).resolve().parent.parent / "HARDWARE_BRINGUP.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| *(\d+) *\| *([^|]+?) *\|", md, flags=re.M)
    assert [(int(n), title) for n, title in rows] == [(i, t) for i, (_, t) in enumerate(check.STEPS, start=1)]
    assert len(md.splitlines()) < 90                 # one page


def test_a_flickering_program_channel_is_swept_until_it_holds_still():
    show = Show(Patch.load(RIG), ProfileLibrary(), [])
    src = check.Manual()
    show.set_source(src)
    found = check.program_channels(show)
    key, tries, fixtures = found["shehds-par-7x18-rgbwauv"]
    assert key == "Program" and tries[:3] == [0, 1, 5] and 251 not in tries and len(fixtures) == 4
    assert found["endyshow-bar-9x4-rgbw"][1][0] == 0
    rep = check.Report()
    # PARs flicker; steady at 0? no; at 1? no; at 5? yes. Bars don't flicker.
    ask, asked = scripted(["y", "n", "n", "y", "n"])
    check.find_program_value(rep, show, src, ask, pause=0)
    show.compute(now=1.0)
    assert show.frames[1][8] == 5, "PAR 1's channel 9 carries the value being tried"
    assert "steady at 5: set the profile's Program defaultValue to 5" in rep.text()
    assert not rep.problems
