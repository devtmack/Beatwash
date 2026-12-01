"""In-app updates: one request to GitHub, a notice on Live, never closing a live show unasked."""

import hashlib
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash import __version__, updater as upd
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.remote import RemoteAccess
from beatwash.server import create_app
from beatwash.show import Show
from beatwash.show import TestPattern as Pattern
from beatwash.updater import Updater, lights_live, parse_version

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
NEXT = "9.9.0"
PAYLOAD = b"pretend installer"


def release(version=NEXT, digest=True, url=None):
    name = f"Beatwash-Setup-{version}.exe"
    return {"tag_name": f"v{version}", "draft": False, "prerelease": False,
            "assets": [{"name": name, "size": len(PAYLOAD),
                        "browser_download_url": url or f"{upd.DOWNLOAD_PREFIX}v{version}/{name}",
                        "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest() if digest else None},
                       {"name": f"Beatwash-{version}-mac.dmg", "size": 1,
                        "browser_download_url": f"{upd.DOWNLOAD_PREFIX}v{version}/Beatwash-{version}-mac.dmg"}]}


def make(tmp_path, rel=None, **kw):
    calls = []

    def fetch(url):
        calls.append(url)
        return rel or release()
    u = Updater(tmp_path / "updates.json", fetch=fetch, download_dir=tmp_path / "dl",
                **{"platform": "win32", "frozen": True, **kw})
    return u, calls


def test_parse_version():
    assert parse_version("v1.2.3") == (1, 2, 3) and parse_version("0.3") == (0, 3, 0)
    assert parse_version("v1.2.3-beta") is None and parse_version("") is None
    assert parse_version(NEXT) > parse_version(__version__)


def test_newer_release_is_offered_with_the_installer(tmp_path):
    u, calls = make(tmp_path)
    u.check()
    d = u.describe()
    assert calls == [upd.LATEST_URL]
    assert d["available"] and d["version"] == NEXT and d["can_install"]
    assert d["download_url"].endswith(f"Beatwash-Setup-{NEXT}.exe")


def test_same_or_older_release_is_quiet(tmp_path):
    u, _ = make(tmp_path, release(__version__))
    u.check()
    assert not u.describe()["available"]


def test_mac_and_source_runs_get_a_link_not_an_install(tmp_path):
    mac, _ = make(tmp_path, platform="darwin")
    mac.check()
    d = mac.describe()
    assert d["available"] and not d["can_install"] and d["download_url"].endswith("-mac.dmg")
    src, _ = make(tmp_path, frozen=False)
    src.check()
    assert not src.describe()["can_install"]


def test_switched_off_or_simulator_makes_no_request(tmp_path):
    u, calls = make(tmp_path)
    u.set_check_on_launch(False)
    again, calls2 = make(tmp_path)            # the setting is saved
    assert again.check_on_launch is False
    again.start()
    sim, calls3 = make(tmp_path / "x", enabled_here=False)
    sim.start()
    assert calls == calls2 == calls3 == []


def test_offline_check_stays_quiet(tmp_path):
    def fetch(url):
        raise OSError("no network")
    u = Updater(tmp_path / "updates.json", fetch=fetch)
    u.check()
    assert u.describe()["available"] is False and u.state == "idle"


def test_only_this_repositorys_downloads_are_used(tmp_path):
    u, _ = make(tmp_path, release(url="https://example.com/Beatwash-Setup-9.9.0.exe"))
    u.check()
    d = u.describe()
    assert d["available"] and not d["can_install"] and d["download_url"] == upd.RELEASES_PAGE


def test_no_digest_means_no_install(tmp_path):
    u, _ = make(tmp_path, release(digest=False))
    u.check()
    assert not u.describe()["can_install"]


class FakeResponse(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_download_is_checked_against_the_digest(tmp_path, monkeypatch):
    u, _ = make(tmp_path)
    u.check()
    monkeypatch.setattr(upd.urllib.request, "urlopen", lambda req, timeout: FakeResponse(PAYLOAD))
    path = u.download()
    assert path.read_bytes() == PAYLOAD and u.state == "downloaded"
    u2, _ = make(tmp_path / "b")
    u2.check()
    monkeypatch.setattr(upd.urllib.request, "urlopen", lambda req, timeout: FakeResponse(b"tampered"))
    with pytest.raises(ValueError):
        u2.download()
    assert u2.installer is None and not list((tmp_path / "b" / "dl").iterdir())


def app_with(tmp_path, live):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    outs = [{"kind": "usb-dmx", "fps": 40.0 if live else 0}]
    show.describe_outputs = lambda: outs
    show.set_source(Pattern())
    u, _ = make(tmp_path)
    u.check()
    u.installer = tmp_path / "Beatwash-Setup.exe"
    u.installer.write_bytes(PAYLOAD)
    exits = []
    u.request_exit = lambda: exits.append(1)
    remote = RemoteAccess(tmp_path / "remote.json", port=8765, announce=False)
    app = create_app(show, tmp_path / "profiles", remote=remote, updater=u)
    app.state.remote = remote
    return app, show, u, exits


def client(app, host="127.0.0.1"):
    try:
        return TestClient(app, client=(host, 50000))
    except TypeError:
        pytest.skip("this Starlette can't set the client address")


def wait_for(cond):
    import time
    end = time.monotonic() + 3
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def test_live_show_needs_confirmation_before_closing(tmp_path):
    app, show, u, exits = app_with(tmp_path, live=True)
    c = client(app)
    assert lights_live(show)
    r = c.post("/api/updates/install", json={}).json()
    assert r["needs_confirm"] and r["lights_live"]
    assert not wait_for(lambda: exits) and u.pending_install is None
    r = c.post("/api/updates/install", json={"confirm": True}).json()
    assert r["needs_confirm"] is False
    assert wait_for(lambda: exits) and u.pending_install == u.installer


def test_idle_show_installs_without_asking(tmp_path):
    app, show, u, exits = app_with(tmp_path, live=False)
    assert not lights_live(show)
    assert client(app).post("/api/updates/install", json={}).json()["needs_confirm"] is False
    assert wait_for(lambda: exits)


def test_killed_or_preview_counts_as_not_live(tmp_path):
    _, show, _, _ = app_with(tmp_path, live=True)
    show.preview_only = True
    assert not lights_live(show)
    show.preview_only, show.killed = False, True
    assert not lights_live(show)


def test_tablets_cant_install_or_change_the_setting(tmp_path):
    app, _, u, exits = app_with(tmp_path, live=False)
    ipad = client(app, "192.168.8.20")       # a paired iPad can see the notice, not install
    code = app.state.remote.start_pairing()["code"]
    assert ipad.post("/api/pair", json={"code": code}).status_code == 200
    assert ipad.get("/api/updates").json()["available"]
    assert ipad.post("/api/updates/install", json={"confirm": True}).status_code == 403
    assert ipad.post("/api/updates", json={"check_on_launch": False}).status_code == 403
    assert u.check_on_launch and not exits


def test_setting_round_trips(tmp_path):
    app, _, u, _ = app_with(tmp_path, live=False)
    c = client(app)
    assert c.get("/api/updates").json()["check_on_launch"] is True
    assert c.post("/api/updates", json={"check_on_launch": False}).json()["check_on_launch"] is False
    assert json.loads((tmp_path / "updates.json").read_text()) == {"check_on_launch": False}


def test_installer_waits_for_beatwash_to_close(tmp_path, monkeypatch):
    u, _ = make(tmp_path)
    u.pending_install = tmp_path / "Beatwash-Setup-9.9.0.exe"
    seen = {}
    monkeypatch.setenv("BEATWASH_LAUNCHER_PID", "4242")
    monkeypatch.setattr(upd.subprocess, "Popen", lambda cmd, **kw: seen.setdefault("cmd", cmd))
    assert u.launch_pending()
    script = seen["cmd"][-1]
    assert script.startswith("Wait-Process -Id ") and "4242" in script and "Start-Process" in script
    assert not make(tmp_path, platform="darwin")[0].launch_pending()
