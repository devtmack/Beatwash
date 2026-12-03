"""Tablets and phones: the laptop is always trusted, other devices pair once and can be
revoked or locked down to Kill only."""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.remote import PIN_TRIES, TOKEN_COOKIE, RemoteAccess, device_name, is_local, qr_svg
from beatwash.server import create_app
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
IPAD_UA = "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"


def app_with(tmp_path):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    ra = RemoteAccess(tmp_path / "remote.json", port=8765, announce=False)
    return create_app(show, tmp_path / "profiles", remote=ra), ra, show


def client(app, host):
    try:
        return TestClient(app, client=(host, 50000), headers={"user-agent": IPAD_UA})
    except TypeError:
        pytest.skip("this Starlette can't set the client address")


def ws_headers(c):
    tok = c.cookies.get(TOKEN_COOKIE)
    return {"cookie": f"{TOKEN_COOKIE}={tok}"} if tok else {}


def paired(app, ra, host="192.168.8.20"):
    ipad = client(app, host)
    code = ra.start_pairing()["code"]
    assert ipad.post("/api/pair", json={"code": code}).status_code == 200
    return ipad


def test_is_local():
    assert is_local("127.0.0.1") and is_local("::1") and is_local("localhost")
    assert not is_local("192.168.1.20") and not is_local(None)


def test_unpaired_device_can_do_nothing(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = client(app, "192.168.8.20")
    r = ipad.get("/console", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pair"
    assert ipad.get("/pair").status_code == 200 and "PIN" in ipad.get("/pair").text
    assert ipad.get("/web/tokens.css").status_code == 200          # the pairing page can draw itself
    assert ipad.get("/api/state").status_code == 401
    assert ipad.get("/web/app.js", follow_redirects=False).status_code == 303
    assert ipad.post("/api/kill", json={"on": True}).status_code == 401 and not show.killed
    for path in ("/ws", "/ws/console"):
        with pytest.raises(WebSocketDisconnect) as e:
            with ipad.websocket_connect(path) as ws:
                ws.receive_json()
        assert e.value.code == 4401
    # a made-up token is no better than none
    ipad.cookies.set(TOKEN_COOKIE, "not-a-real-token")
    assert ipad.get("/api/state").status_code == 401


def test_laptop_works_without_pairing(tmp_path):
    app, ra, show = app_with(tmp_path)
    laptop = client(app, "127.0.0.1")
    assert laptop.get("/api/state").status_code == 200
    assert laptop.post("/api/kill", json={"on": True}).json()["killed"]
    with laptop.websocket_connect("/ws") as ws:
        assert ws.receive_json()["t"] == "frame"
    with laptop.websocket_connect("/ws/console") as ws:
        assert ws.receive_json()["t"] == "hello"


def test_pair_by_qr_code(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = client(app, "192.168.8.20")
    laptop = client(app, "127.0.0.1")
    offer = laptop.post("/api/remote/pairing", json={"on": True}).json()
    code = ra.offer["code"]
    if offer["pairing"]:                       # only when this machine has a LAN address
        assert offer["pairing"]["qr"].startswith("<svg") and len(offer["pairing"]["pin"]) == 6
    r = ipad.post("/api/pair", json={"code": code})
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    assert ipad.get("/api/state").status_code == 200
    assert ipad.get("/console").status_code == 200
    with ipad.websocket_connect("/ws", headers=ws_headers(ipad)) as ws:
        assert ws.receive_json()["t"] == "frame"
    # the code is single use
    phone = client(app, "192.168.8.21")
    assert phone.post("/api/pair", json={"code": code}).status_code == 403
    assert [d["name"] for d in laptop.get("/api/remote").json()["devices"]] == ["iPad"]


def test_pair_by_pin_and_guessing_is_stopped(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = client(app, "192.168.8.20")
    pin = ra.start_pairing()["pin"]
    wrong = "%06d" % ((int(pin) + 1) % 10**6)
    assert ipad.post("/api/pair", json={"pin": wrong}).status_code == 403
    assert ipad.post("/api/pair", json={"pin": pin}).status_code == 200
    assert ipad.get("/api/state").status_code == 200

    pin = ra.start_pairing()["pin"]
    wrong = "%06d" % ((int(pin) + 1) % 10**6)
    for _ in range(PIN_TRIES):
        client(app, "192.168.8.30").post("/api/pair", json={"pin": wrong})
    assert ra.offer is None                                    # too many guesses: code thrown away
    assert client(app, "192.168.8.30").post("/api/pair", json={"pin": pin}).status_code == 403


def test_pairing_code_expires(tmp_path, monkeypatch):
    app, ra, show = app_with(tmp_path)
    pin = ra.start_pairing()["pin"]
    ra.offer["until"] = time.time() - 1
    assert client(app, "192.168.8.20").post("/api/pair", json={"pin": pin}).status_code == 403


def test_revoke_cuts_an_open_socket(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = paired(app, ra)
    laptop = client(app, "127.0.0.1")
    dev = laptop.get("/api/remote").json()["devices"][0]
    with ipad.websocket_connect("/ws/console", headers=ws_headers(ipad)) as ws:
        assert ws.receive_json()["t"] == "hello"
        assert ws.receive_json()["t"] == "state"
        assert laptop.post("/api/remote/revoke", json={"id": dev["id"]}).status_code == 200
        with pytest.raises(WebSocketDisconnect) as e:
            for _ in range(50):
                ws.receive_json()
        assert e.value.code == 4401
    assert ipad.get("/api/state").status_code == 401
    assert laptop.get("/api/remote").json()["devices"] == []


def test_lock_leaves_only_kill(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = paired(app, ra)
    laptop = client(app, "127.0.0.1")
    assert ipad.post("/api/master", json={"value": 0.5}).status_code != 403
    laptop.post("/api/remote", json={"locked": True})
    assert ipad.post("/api/master", json={"value": 0.2}).status_code == 403
    assert ipad.post("/api/kill", json={"on": True}).json()["killed"] and show.killed
    assert ipad.post("/api/kill", json={"on": False}).status_code == 403 and show.killed
    assert ipad.get("/api/state").status_code == 200                       # can still watch
    show.killed = False
    with ipad.websocket_connect("/ws/console", headers=ws_headers(ipad)) as ws:
        ws.receive_json()
        assert ws.receive_json()["remote_locked"] is True
        ws.send_json({"t": "master", "value": 0.1, "seq": 1})
        ws.send_json({"t": "kill", "on": True, "seq": 2})
        acks = {}
        for _ in range(50):
            m = ws.receive_json()
            if m["t"] == "ack":
                acks[m["seq"]] = m
            if len(acks) == 2:
                break
        assert not acks[1]["ok"] and "locked" in acks[1]["error"]
        assert acks[2]["ok"] and show.killed
    assert laptop.post("/api/kill", json={"on": False}).json()["killed"] is False   # the laptop isn't locked


def test_only_the_laptop_manages_devices(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = paired(app, ra)
    assert ipad.post("/api/remote/pairing", json={"on": True}).status_code == 403
    assert ipad.post("/api/remote", json={"locked": False}).status_code == 403
    dev = ra.devices[0]["id"]
    assert ipad.post("/api/remote/revoke", json={"id": dev}).status_code == 403
    assert "devices" not in ipad.get("/api/remote").json()


def test_other_websites_are_refused(tmp_path):
    app, ra, show = app_with(tmp_path)
    laptop = client(app, "127.0.0.1")
    r = laptop.post("/api/kill", json={"on": True}, headers={"origin": "http://evil.example"})
    assert r.status_code == 403 and not show.killed
    with pytest.raises(WebSocketDisconnect):
        with laptop.websocket_connect("/ws/console", headers={"origin": "http://evil.example"}) as ws:
            ws.receive_json()
    assert laptop.post("/api/kill", json={"on": True}, headers={"origin": "http://testserver"}).json()["killed"]


def test_devices_are_saved_without_their_tokens(tmp_path):
    app, ra, show = app_with(tmp_path)
    ipad = paired(app, ra)
    ra.set_locked(True)
    tok = ipad.cookies.get(TOKEN_COOKIE)
    saved = (tmp_path / "remote.json").read_text()
    assert tok not in saved and json.loads(saved)["locked"]
    again = RemoteAccess(tmp_path / "remote.json", announce=False)
    assert again.locked and again.device_for(tok)["name"] == "iPad"
    assert again.permits("192.168.8.20", tok) and not again.may_change("192.168.8.20", tok)


def test_device_names():
    assert device_name(IPAD_UA) == "iPad"
    assert device_name("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15) Version/17 Mobile/15E148 Safari") == "iPad"
    assert device_name("Mozilla/5.0 (Linux; Android 14; Pixel 8)") == "Android"
    assert device_name("") == "Device"


def test_page_is_installable(tmp_path):
    app, _, _ = app_with(tmp_path)
    c = client(app, "127.0.0.1")
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone"
    for icon in m.json()["icons"]:
        assert c.get(icon["src"]).status_code == 200
    html = c.get("/").text
    assert 'rel="manifest"' in html and "apple-touch-icon" in html
    assert "fonts.googleapis" not in html                  # works with no internet at the venue
    assert c.get("/web/fonts/roboto-condensed-400.woff2").status_code == 200


def test_qr_code():
    svg = qr_svg("http://192.168.8.2:8765/")
    assert svg.startswith("<svg") and "path" in svg
