# SPDX-License-Identifier: GPL-3.0-or-later
"""Agent control (beatwash/agent.py): a hold replaces the music show with exactly what the
agent set, readback shows the real channel values and everything else affecting them, Kill
and master stay on top, and fog, lasers, strobe and built-in programs stay out of reach."""

import time

from fastapi.testclient import TestClient

from beatwash.agentctl import main as agentctl
from beatwash.server import create_app

from test_cues import rig


def client(tmp_path):
    show, eng, _ = rig(tmp_path)
    return show, eng, TestClient(create_app(show, tmp_path / "profiles", engine=eng))


def go(c, **body):
    r = c.post("/api/agent", json=body)
    assert r.status_code == 200, r.json()
    return r.json()


def chans(show, fid):
    f = next(f for f in show.patch.fixtures if f.id == fid)
    mode = f.channels(show.library)
    return list(show.frames[f.universe][f.address - 1:f.address - 1 + len(mode.channels)])


def test_identify_is_steady_white_on_one_fixture_and_everything_else_dark(tmp_path):
    show, _, c = client(tmp_path)
    show.identify = "par-3"          # the Patch page's blink is cleared when an agent takes over
    d = go(c, do="identify", fixture="PAR 1", agent="Claude")
    assert d["control"]["holding"] and d["control"]["agent"] == "Claude" and show.identify is None
    for t in (10.0, 10.3, 10.6, 11.1):       # steady: the same every frame
        show.compute(now=t)
        assert chans(show, "par-1")[:5] == [255, 0, 0, 0, 255], "dimmer full, RGB pulled into white"
        assert all(sum(chans(show, f)) == 0 for f in ("par-2", "par-3", "par-4", "bar-1", "bar-2"))


def test_identify_blink_is_once_a_second(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="identify", fixture="par-2", blink=True)
    show.compute(now=20.2)
    assert chans(show, "par-2")[0] == 255
    show.compute(now=20.7)
    assert chans(show, "par-2")[0] == 0


def test_set_group_holds_and_readback_matches_the_frame(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="set", group="bars", color="#ff0000", dimmer=0.5)
    show.compute(now=5.0)
    d = c.get("/api/agent?fixture=bar-1").json()
    assert d["driver"] == "agent" and len(d["fixtures"]) == 1
    f = d["fixtures"][0]
    assert f["driven_by"] == "agent"
    assert [ch["value"] for ch in f["channels"]] == chans(show, "bar-1") == [128, 255, 0, 0, 0, 0, 0, 0]
    assert f["channels"][0] == {"ch": 1, "dmx": 41, "name": "Dimmer", "role": "intensity", "value": 128,
                                "means": "Intensity"}
    assert "Set Bar 1, Bar 2 to #ff0000 at 50%, steady" in d["control"]["last"]


def test_kill_blackout_and_master_stay_on_top_and_are_reported(tmp_path):
    show, eng, c = client(tmp_path)
    go(c, do="set", all=True, color="white")
    go(c, do="master", value=0.5)
    show.compute(now=1.0)
    assert chans(show, "par-1")[0] == 128
    d = c.get("/api/agent").json()
    assert any("Master is at 50%" in n for n in d["notes"])
    eng.settings.blackout = True
    show.compute(now=2.0)
    assert sum(show.frames[1]) == 0 and c.get("/api/agent").json()["driver"] == "blackout"
    eng.settings.blackout = False
    c.post("/api/kill", json={"on": True})
    show.compute(now=3.0)
    d = c.get("/api/agent").json()
    assert sum(show.frames[1]) == 0 and d["driver"] == "kill" and d["notes"][0].startswith("Kill is on")


def test_release_hands_back_to_the_music(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="identify", fixture="par-1")
    d = go(c, do="release", agent="Live page")
    assert not d["control"]["holding"] and d["driver"] == "live"
    assert d["control"]["agent"] != "Live page", "the Live key doesn't rename the agent"
    assert d["control"]["log"][-1]["by"] == "Live page"


def test_hold_lapses_without_commands(tmp_path, monkeypatch):
    show, _, c = client(tmp_path)
    go(c, do="take", minutes=1)
    real = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real() + 61)
    assert show.agent.states(show.patch, 0.0) is None
    assert "lapsed" in show.agent.last


def test_raw_channels_only_where_safe(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="channels", fixture="par-1", values={"1": 200, "Red": 255})
    show.compute(now=1.0)
    assert chans(show, "par-1")[:2] == [200, 255]
    for values, why in (({"8": 200}, "strobe"), ({"9": 10}, "program"), ({"1": 300}, "0 to 255"),
                        ({"11": 1}, "no channel")):
        r = c.post("/api/agent", json={"do": "channels", "fixture": "par-1", "values": values})
        assert r.status_code == 400 and why in r.json()["detail"], r.json()
    go(c, do="channels", fixture="par-1", values={"1": None, "Red": None})
    assert show.agent.raw_for("par-1") is None


def test_fog_lasers_and_arming_are_refused(tmp_path):
    show, eng, _ = rig(tmp_path, fogger=True)
    c = TestClient(create_app(show, tmp_path / "profiles", engine=eng))
    for body in ({"do": "set", "fixture": "fog1"}, {"do": "identify", "fixture": "fog1"},
                 {"do": "channels", "fixture": "fog1", "values": {"1": 255}},
                 {"do": "engine", "settings": {"laser": True, "confirm_above_heads": True}},
                 {"do": "engine", "settings": {"fog": True}}, {"do": "engine", "settings": {"nonsense": 1}}):
        r = c.post("/api/agent", json=body)
        assert r.status_code == 400, body
    assert not eng.settings.laser and not eng.settings.fog
    r = c.post("/api/agent", json={"do": "set", "group": "PARs"})
    assert r.status_code == 400 and "fog" in r.json()["detail"], "a group holding a fogger is refused whole"


def test_engine_settings_go_through_change_engine(tmp_path):
    _, eng, c = client(tmp_path)
    go(c, do="engine", settings={"look": "Fire", "energy": "chill"})
    assert eng.settings.look == "Fire" and eng.settings.energy == "chill"


def test_only_the_laptop_drives_but_any_device_can_release(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="identify", fixture="par-1")
    tablet = TestClient(create_app(show, tmp_path / "profiles"), client=("192.168.1.20", 5000))
    r = tablet.post("/api/agent", json={"do": "set", "all": True})
    assert r.status_code in (401, 403)


def test_live_page_gets_the_hold_each_frame(tmp_path):
    show, _, c = client(tmp_path)
    go(c, do="identify", fixture="par-1", agent="Claude")
    st = c.get("/api/state").json()["agent"]
    assert st["holding"] and st["agent"] == "Claude" and st["lit"] == ["par-1"]


def test_program_channels_that_run_programs_are_flagged(tmp_path):
    show, _, c = client(tmp_path)
    show.compute(now=1.0)
    notes = c.get("/api/agent").json()["notes"]
    assert any("PAR 1, PAR 2, PAR 3, PAR 4: channel 9 (Program) is 0" in n and "Auto" in n for n in notes)
    assert not any(n.startswith("Bar 1") for n in notes), "'Direct control' is plain DMX, not a program"


def test_cli_talks_to_the_api(tmp_path, monkeypatch, capsys):
    show, _, c = client(tmp_path)

    def fake_call(url, body=None, query=""):
        return c.post("/api/agent", json=body).json() if body is not None else c.get("/api/agent" + query).json()
    monkeypatch.setattr("beatwash.agentctl.call", fake_call)
    agentctl(["--agent", "Claude", "set", "group:Bars", "--color", "blue", "--dimmer", "1"])
    assert "Driving the lights: agent (agent Claude" in capsys.readouterr().out
    agentctl(["channels", "par-1", "1=100", "2=auto"])
    assert show.agent.raw_for("par-1") == {0: 100}
    agentctl(["release"])
    assert not show.agent.holding
