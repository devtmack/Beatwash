"""Untrusted input: file names from the API, junk on every write route, and the console socket."""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from beatwash.cues import CueEngine
from beatwash.engine import build_engine
from beatwash.engine.music import SimMusic
from beatwash.engine.recorder import ShowRecorder
from beatwash.engine.user_effects import UserEffectStore
from beatwash.fixtures import ProfileLibrary
from beatwash.midi import Midi
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.remote import RemoteAccess
from beatwash.server import CONSOLE_MAX_MESSAGE, create_app
from beatwash.setup import SetupFlow
from beatwash.show import Show
from beatwash.venues import VenueStore

ROOT = Path(__file__).resolve().parent.parent
RIG = ROOT / "shows" / "tmack-rig.json"
RGB = json.loads((ROOT / "beatwash" / "profiles" / "generic-rgb.json").read_text(encoding="utf-8"))


def full_app(tmp: Path):
    eng = build_engine({"sim": SimMusic(t0=0.0)}, settings_path=tmp / "settings.json")
    eng.manual = CueEngine(tmp / "cues.json")
    eng.user_effects = UserEffectStore(tmp / "effects.json")
    eng.recorder = ShowRecorder(tmp / "recordings")
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()], show_path=tmp / "show.json")
    show.set_source(eng)
    midi = Midi(show, eng, tmp / "midi.json")
    venues = VenueStore(tmp / "venues", show, engine=eng, midi=midi, user_profile_dir=tmp / "data" / "profiles")
    app = create_app(show, tmp / "data" / "profiles", engine=eng, midi=midi, venues=venues,
                     remote=RemoteAccess(tmp / "remote.json", announce=False),
                     setup=SetupFlow(tmp / "setup.json", fresh=False))
    show.compute(now=1.0)
    return app, show


def test_a_profile_name_cannot_leave_the_profiles_folder(tmp_path):
    lib = ProfileLibrary()
    for bad in ("../escape", "a/b", "..", "", "UPPER", "a\\b"):
        with pytest.raises(ValueError):
            lib.add(bad, RGB, tmp_path / "profiles")
    app, show = full_app(tmp_path)
    r = TestClient(app).post("/api/profiles", json={"key": "../../../Escape Me", "profile": RGB})
    assert r.status_code == 200 and "escape-me" in show.library.profiles
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("escape*")] == ["data/profiles/escape-me.json"]


JUNK = [{}, [], "x", 5, {"key": "../../junk", "profile": {}, "name": 5, "id": [], "data": "x", "count": "lots"},
        {"name": None, "fixtures": "x", "profile": {"a": 1}, "on": "yes", "t": 1, "action": 7, "count": 10 ** 9}]


def test_no_write_route_breaks_on_junk(tmp_path):
    """Every POST, PUT and DELETE answers junk with an error it means (or shrugs it off), never a crash."""
    app, _ = full_app(tmp_path)
    client = TestClient(app, raise_server_exceptions=False)
    broken = []
    for route in app.routes:
        for method in sorted((getattr(route, "methods", None) or set()) & {"POST", "PUT", "PATCH", "DELETE"}):
            path = re.sub(r"\{[^}]+\}", "zz", getattr(route, "path", ""))
            for body in JUNK:
                if client.request(method, path, json=body).status_code == 500:
                    broken.append(f"{method} {path} {body!r}")
    assert not broken
    assert not any(p.name.startswith("junk") for p in tmp_path.parent.rglob("junk*"))


def test_console_shrugs_off_junk_and_drops_huge_messages(tmp_path):
    app, _ = full_app(tmp_path)
    client = TestClient(app)
    with client.websocket_connect("/ws/console") as ws:
        assert ws.receive_json()["t"] == "hello"
        ws.send_text("{not json")
        ws.send_bytes(b"\x00\x01")
        ws.send_text("[1, 2]")
        ws.send_json({"t": "ping", "c": 7})
        for _ in range(50):
            m = ws.receive_json()
            if m["t"] == "pong":
                break
        assert m == {"t": "pong", "c": 7}                 # still answering after the junk
        ws.send_text(json.dumps({"t": "ping", "c": "x" * CONSOLE_MAX_MESSAGE}))
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(100):
                ws.receive_json()
        assert closed.value.code == 1009
