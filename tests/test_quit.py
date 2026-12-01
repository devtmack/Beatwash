"""Quitting from the tray, Dock or Cmd-Q: lights go dark first, and no tray means no change."""
import sys
import types
from pathlib import Path

from beatwash import tray
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.show import Show, Source

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def test_no_tray_off_windows_and_mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert tray.create("http://x/", lambda: None) is None


def test_tray_menu_has_open_and_quit(monkeypatch):
    made = {}

    class Menu:
        def __init__(self, *items):
            made["items"] = items

    class Item:
        def __init__(self, text, action, default=False):
            self.text, self.action, self.default = text, action, default

    class Icon:
        def __init__(self, name, image, title, menu):
            made["title"] = title

    fake = types.SimpleNamespace(Menu=Menu, MenuItem=Item, Icon=Icon)
    monkeypatch.setitem(sys.modules, "pystray", fake)
    img = types.SimpleNamespace(open=lambda p: types.SimpleNamespace(
        convert=lambda m: types.SimpleNamespace(resize=lambda size: "image")))
    monkeypatch.setitem(sys.modules, "PIL", types.SimpleNamespace(Image=img))
    monkeypatch.setitem(sys.modules, "PIL.Image", img)
    monkeypatch.setattr(sys, "platform", "win32")
    quit_calls = []
    t = tray.create("http://127.0.0.1:8765/", lambda: quit_calls.append(1))
    assert t is not None
    open_item, quit_item = made["items"]
    assert (open_item.text, open_item.default) == ("Open Beatwash", True)
    assert quit_item.text == "Quit Beatwash"
    quit_item.action()
    assert quit_calls == [1]


def test_stop_blacks_out_the_rig():
    class Bright(Source):
        def states(self, fixtures, now):
            from beatwash.show import LightState
            return {f.id: LightState(intensity=1.0, color=(1, 1, 1)) for f in fixtures}

    out = FakeOutput()
    show = Show(Patch.load(RIG), ProfileLibrary(), [out])
    show.set_source(Bright())
    show.tick()
    assert any(any(b) for b in out.last.values())
    show.stop()
    assert not any(any(b) for b in out.last.values())
