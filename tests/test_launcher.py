"""The Windows build's entry point: restarts after a crash, stops on a clean exit."""

import sys

from beatwash import launcher


class FakeChild:
    codes = []

    def __init__(self, cmd, **kw):
        self.cmd = cmd
        FakeChild.calls.append(cmd)

    def wait(self):
        return FakeChild.codes.pop(0)


def test_restarts_after_crash_then_stops(monkeypatch):
    FakeChild.calls, FakeChild.codes = [], [1, 0]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(launcher.subprocess, "Popen", FakeChild)
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    assert launcher.main(["--sim"]) == 0
    first, second = FakeChild.calls
    assert first[1:] == [launcher.CHILD, "--sim"]
    assert second[1:] == [launcher.CHILD, "--no-browser", "--sim"]   # no second browser tab


def test_already_running_does_not_loop(monkeypatch):
    FakeChild.calls, FakeChild.codes = [], [3]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(launcher.subprocess, "Popen", FakeChild)
    assert launcher.main([]) == 3 and len(FakeChild.calls) == 1


def test_child_runs_the_app(monkeypatch):
    seen = {}
    import beatwash.__main__ as app
    monkeypatch.setattr(app, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    launcher.main([launcher.CHILD, "--sim"])
    assert seen["argv"] == ["--sim"]


def test_mac_app_runs_in_one_process(monkeypatch):
    """The menu-bar icon and Dock Quit belong to the launched process, so no supervisor on macOS."""
    seen = {}
    import beatwash.__main__ as app
    monkeypatch.setattr(app, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: 1 / 0)
    launcher.main(["--sim"])
    assert seen["argv"] == ["--sim"]
