"""The hardware check runs end to end against a fake cable, with scripted answers."""

import time
from pathlib import Path

from beatwash import check
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import OpenDmxOutput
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
        assert check.check_cable(rep, out, wait=0.5)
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
    assert rep.problems and "Cable opens" in rep.problems[0]


def test_yes_accepts_skip():
    ask, _ = scripted(["maybe", "s"])
    assert check.yes(ask, "?") is None
