"""Tablets and phones: only this laptop until allowed, then anyone on the Wi-Fi."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.remote import RemoteAccess, is_local, qr_svg
from beatwash.server import create_app
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def app_with(tmp_path):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    ra = RemoteAccess(tmp_path / "remote.json", port=8765, announce=False)
    return create_app(show, tmp_path / "profiles", remote=ra), ra


def client(app, host):
    try:
        return TestClient(app, client=(host, 50000))
    except TypeError:
        pytest.skip("this Starlette can't set the client address")


def test_is_local():
    assert is_local("127.0.0.1") and is_local("::1") and is_local("localhost")
    assert not is_local("192.168.1.20") and not is_local(None)


def test_tablet_is_refused_until_allowed(tmp_path):
    app, ra = app_with(tmp_path)
    ipad, laptop = client(app, "192.168.8.20"), client(app, "127.0.0.1")
    r = ipad.get("/")
    assert r.status_code == 403 and "Allow tablets and phones" in r.text
    assert ipad.get("/api/state").status_code == 403
    with pytest.raises(Exception):
        with ipad.websocket_connect("/ws") as ws:
            ws.receive_json()
    assert laptop.get("/api/state").status_code == 200
    assert laptop.post("/api/remote", json={"allowed": True}).json()["allowed"]
    assert ipad.get("/").status_code == 200
    with ipad.websocket_connect("/ws") as ws:
        assert ws.receive_json()["t"] == "frame"


def test_allowed_is_saved(tmp_path):
    app, ra = app_with(tmp_path)
    ra.set_allowed(True)
    assert RemoteAccess(tmp_path / "remote.json", announce=False).allowed
    ra.set_allowed(False)
    assert not RemoteAccess(tmp_path / "remote.json", announce=False).allowed


def test_page_is_installable(tmp_path):
    app, _ = app_with(tmp_path)
    c = client(app, "127.0.0.1")
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone"
    for icon in m.json()["icons"]:
        assert c.get(icon["src"]).status_code == 200
    html = c.get("/").text
    assert 'rel="manifest"' in html and "apple-touch-icon" in html
    assert "fonts.googleapis" not in html                  # works with no internet at the venue
    assert c.get("/web/fonts/ubuntu-300.woff2").status_code == 200


def test_qr_code():
    svg = qr_svg("http://192.168.8.2:8765/")
    assert svg.startswith("<svg") and "path" in svg
