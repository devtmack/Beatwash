"""First-run setup wizard: step flow, auto-addressing and overlaps, applying the rig,
the test patterns and saving a venue."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.engine.core import LiveEngine, Settings
from beatwash.engine.music import SimMusic
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.outputs.routing import RoutingOutput
from beatwash.patch import Patch
from beatwash.server import create_app
from beatwash.setup import STEPS, SetupFlow, SetupTest, build_patch, channel_map, output_routing, overlaps, plan
from beatwash.show import Idle, Show
from beatwash.venues import VenueStore

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
PAR = {"profile": "shehds-par-7x18-rgbwauv", "mode": "10ch"}
BAR = {"profile": "endyshow-bar-9x4-rgbw", "mode": "8ch"}
FOG = {"name": "Fogger", "categories": ["Smoke"],
       "availableChannels": {"Fog": {"capability": {"type": "Fog"}}},
       "modes": [{"name": "1ch", "channels": ["Fog"]}]}


def lib(tmp_path=None):
    return ProfileLibrary([tmp_path / "profiles"] if tmp_path else [])


def rig(tmp_path, sim=True):
    profiles = tmp_path / "profiles"
    library = ProfileLibrary([profiles])
    routing = RoutingOutput(None, sim=sim)
    show = Show(Patch.load(RIG), library, [FakeOutput(), routing], show_path=tmp_path / "show.json")
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, Settings(), seed=1)
    show.set_source(eng)
    flow = SetupFlow(tmp_path / "setup.json", fresh=True)
    venues = VenueStore(tmp_path / "venues", show, engine=eng, user_profile_dir=profiles)
    client = TestClient(create_app(show, profiles, engine=eng, venues=venues, setup=flow))
    return show, eng, flow, venues, client


# ============================================================================ flow
def test_flow_walks_every_step_and_records_choices(tmp_path):
    flow = SetupFlow(tmp_path / "setup.json")
    assert flow.first_run and flow.step == "welcome"
    flow.act("next", choice={"music": "xdj"})
    assert flow.step == "output" and flow.choices["welcome"] == {"music": "xdj"}
    flow.act("skip")
    assert flow.step == "fixtures" and flow.skipped_steps == ["output"]
    flow.act("back")
    assert flow.step == "output"
    flow.act("next", choice={"kind": "sim"})
    assert "output" not in flow.skipped_steps          # chosen after all
    for _ in range(3):
        flow.act("next")
    assert flow.step == "save"
    flow.act("next")                                   # last step: stays put until finished
    assert flow.step == "save" and flow.first_run
    flow.act("finish")
    assert flow.done and not flow.skipped and not flow.first_run


def test_something_off_links_back_to_any_step(tmp_path):
    flow = SetupFlow(None)
    flow.act("goto", "test")
    flow.act("goto", "fixtures")
    assert flow.step == "fixtures"
    with pytest.raises(ValueError):
        flow.act("goto", "nowhere")
    with pytest.raises(ValueError):
        flow.act("dance")


def test_skip_all_closes_the_wizard_and_it_stays_closed(tmp_path):
    path = tmp_path / "setup.json"
    flow = SetupFlow(path)
    flow.act("next")
    flow.act("skip_all")
    assert flow.done and flow.skipped
    again = SetupFlow(path, fresh=True)                # next launch: it doesn't open by itself
    assert not again.first_run and again.step == "output"


def test_rerun_from_live_starts_over_but_never_counts_as_first_run(tmp_path):
    flow = SetupFlow(tmp_path / "setup.json")
    flow.act("finish")
    flow.act("restart")
    assert flow.step == "welcome" and not flow.first_run


def test_skipping_the_last_step_closes_the_wizard(tmp_path):
    flow = SetupFlow(None)
    flow.act("goto", "save")
    flow.act("skip")
    assert flow.done and flow.skipped


def test_existing_install_is_not_a_first_run(tmp_path):
    assert SetupFlow(tmp_path / "a.json", fresh=True).first_run
    old = SetupFlow(tmp_path / "b.json", fresh=False)
    assert not old.first_run
    assert json.loads((tmp_path / "b.json").read_text())["done"] is True


def test_corrupt_state_file_starts_fresh(tmp_path):
    path = tmp_path / "setup.json"
    path.write_text("{not json")
    flow = SetupFlow(path, fresh=True)
    assert flow.first_run and flow.step == "welcome"


# ============================================================================ addressing
def test_auto_address_packs_fixtures_from_the_start_address():
    library = lib()
    res = plan([{**PAR, "count": 4}, {**BAR, "count": 2}], library, start=1)
    addr = [(f["name"], f["address"], f["universe"]) for f in res["fixtures"]]
    assert [a[1:] for a in addr] == [(1, 1), (11, 1), (21, 1), (31, 1), (41, 1), (49, 1)]
    assert addr[0][0] == "Flat PAR 7x18W RGBWA+UV 1" and addr[5][0] == "LED Wash Bar 9x4W RGBW 2"
    assert res["overlaps"] == [] and res["next_address"] == 57
    assert {f["group"] for f in res["fixtures"]} == {"PARs", "Bars"}


def test_start_address_is_editable():
    res = plan([{**PAR, "count": 2}], lib(), start=101)
    assert [f["address"] for f in res["fixtures"]] == [101, 111]


def test_fixture_that_would_cross_512_moves_to_the_next_universe():
    res = plan([{**PAR, "count": 3}], lib(), start=493)
    assert [(f["universe"], f["address"]) for f in res["fixtures"]] == [(1, 493), (1, 503), (2, 1)]
    assert res["overlaps"] == []


def test_pinned_address_overlap_is_reported():
    res = plan([{**PAR, "count": 2}, {**BAR, "address": 15}], lib(), start=1)
    assert len(res["overlaps"]) == 1
    o = res["overlaps"][0]
    assert (o["from"], o["to"], o["universe"]) == (15, 20, 1)
    assert "share channels 15-20" in o["message"]


def test_pinned_address_past_512_is_reported():
    res = plan([{**PAR, "address": 508}], lib())
    assert res["overlaps"] and "past 512" in res["overlaps"][0]["message"]


def test_overlap_with_the_existing_rig_when_adding():
    library = lib()
    existing = Patch.load(RIG).fixtures           # PARs 1-40, bars 41-56
    res = plan([BAR], library, start=50, existing=existing)
    names = {(o["a"], o["b"]) for o in res["overlaps"]}
    assert any("Bar" in b for _, b in names)
    clean = plan([BAR], library, start=57, existing=existing)
    assert clean["overlaps"] == []
    # existing fixtures never get reported against each other, only against new ones
    assert overlaps([], existing, library) == []


def test_channel_map_lists_spans_per_universe_in_order():
    res = plan([{**PAR, "count": 2}], lib(), start=495)
    m = res["map"]
    assert [(r["start"], r["end"]) for r in m["1"]] == [(495, 504)]
    assert [(r["start"], r["end"]) for r in m["2"]] == [(1, 10)]
    assert channel_map([], None, None) == {}


def test_plan_rejects_bad_input():
    library = lib()
    for items, kw in (([], {}), ([{"profile": "nope"}], {}), ([{**PAR, "count": 0}], {}),
                      ([PAR], {"start": 0}), ([PAR], {"start": 600})):
        with pytest.raises(ValueError):
            plan(items, library, **kw)


def test_build_patch_spreads_new_fixtures_left_to_right():
    library = lib()
    res = plan([{**PAR, "count": 4}], library)
    patch = build_patch(res["fixtures"], Patch.load(RIG), replace=True)
    xs = [f.x for f in patch.fixtures]
    assert xs == sorted(xs) and len(patch.fixtures) == 4 and patch.validate(library) == []
    assert all(f.groups == ["PARs"] for f in patch.fixtures)
    added = build_patch(plan([BAR], library, start=57)["fixtures"], Patch.load(RIG), replace=False)
    assert len(added.fixtures) == 7 and added.validate(library) == []


def test_output_choices_become_routes():
    assert output_routing({"kind": "sim"}) == {"routes": []}
    assert output_routing({"kind": "usb-dmx", "port": "COM4"})["routes"][0]["port"] == "COM4"
    a = output_routing({"kind": "art-net", "host": "10.0.0.5", "target": 0})["routes"][0]
    assert a["kind"] == "art-net" and a["host"] == "10.0.0.5"
    with pytest.raises(ValueError):
        output_routing({"kind": "carrier pigeon"})


# ============================================================================ API
def test_api_moves_the_flow_and_detects_hardware(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    r = client.get("/api/setup").json()
    assert r["first_run"] and r["step"] == "welcome" and r["steps"] == list(STEPS)
    d = client.get("/api/setup/detect").json()
    keys = [m["key"] for m in d["music"]]
    assert keys == ["xdj", "rekordbox", "audio"]
    assert "cables" in d["outputs"] and "nodes" in d["outputs"]
    r = client.post("/api/setup", json={"action": "next", "choice": {"music": "audio"}}).json()
    assert r["step"] == "output"
    assert client.post("/api/setup", json={"action": "fly"}).status_code == 400


def test_rekordbox_needs_its_notice_accepted(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)

    class Rb:
        enabled = False

        def describe(self):
            return {"name": "rekordbox", "enabled": self.enabled, "connected": False,
                    "status": "Off", "notice": "The source's own notice"}

        def set_enabled(self, on):
            self.enabled = on

    rb = eng.music_sources["rekordbox"] = Rb()
    m = {x["key"]: x for x in client.get("/api/setup/detect").json()["music"]}["rekordbox"]
    assert m["present"] and not m["enabled"] and m["notice"] == "The source's own notice"
    r = client.post("/api/setup/music", json={"source": "rekordbox"})
    assert r.status_code == 400 and "notice" in r.json()["detail"]
    assert not rb.enabled                       # no reading before the notice is accepted
    assert client.post("/api/setup/music", json={"source": "rekordbox", "accept_notice": True}).status_code == 200
    assert eng.settings.music == "rekordbox" and rb.enabled
    # not installed: a clear no rather than a dead source
    assert client.post("/api/setup/music", json={"source": "xdj"}).status_code == 400


def test_no_hardware_choice_leaves_no_physical_route(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    r = client.post("/api/setup/output", json={"kind": "sim"})
    assert r.status_code == 200 and show.patch.output_routing == {"routes": []}
    bad = client.post("/api/setup/output", json={"kind": "art-net", "host": "not an ip", "target": 0})
    assert bad.status_code == 400


def test_fixtures_step_replaces_the_rig_and_refuses_overlaps(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    items = [{**PAR, "count": 2}, {**BAR, "count": 1}]
    p = client.post("/api/setup/plan", json={"items": items, "start": 1}).json()
    assert [f["address"] for f in p["fixtures"]] == [1, 11, 21]
    bad = client.post("/api/setup/fixtures", json={"items": [PAR, {**BAR, "address": 5}]})
    assert bad.status_code == 422 and bad.json()["overlaps"]
    assert len(show.patch.fixtures) == 6                 # the rig is untouched
    ok = client.post("/api/setup/fixtures", json={"items": items, "start": 1})
    assert ok.status_code == 200
    assert [f.address for f in show.patch.ordered()] == [1, 11, 21]
    saved = json.loads((tmp_path / "show.json").read_text())
    assert len(saved["fixtures"]) == 3


def test_test_step_runs_sweep_and_chase_then_hands_back(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    profiles = tmp_path / "profiles"
    show.library.add("fogger", FOG, profiles)
    patch = Patch.from_dict(show.patch.to_dict())
    from beatwash.patch import PatchedFixture
    patch.fixtures.append(PatchedFixture("fog-1", "Fog", "fogger", "1ch", address=100, x=0.5))
    show.set_patch(patch)
    r = client.post("/api/setup/test", json={"mode": "chase"}).json()
    assert r["test"] == "chase" and isinstance(show.source, SetupTest)
    src = show.source
    lit = []
    for k in range(6):
        st = src.states(show, src.started + 0.1 + k * SetupTest.CHASE_STEP_S)
        assert "fog-1" not in st                          # never lights fog or lasers
        lit.append([fid for fid, s in st.items() if s.intensity > 0])
    assert [len(x) for x in lit] == [1] * 6
    assert [x[0] for x in lit] == [f.id for f in show.patch.ordered() if f.id != "fog-1"]
    show.killed = True                                    # Kill sits above the test
    assert all(v == 0 for fr in show.compute().values() for v in fr)
    show.killed = False
    client.post("/api/setup/test", json={"mode": "sweep"})
    assert show.source.mode == "sweep" and show.source.previous is eng   # no stacking of tests
    client.post("/api/setup/test", json={"mode": "off"})
    assert show.source is eng
    assert client.post("/api/setup/test", json={"mode": "strobe"}).status_code == 400


def test_a_forgotten_test_hands_back_by_itself(tmp_path):
    show = Show(Patch.load(RIG), lib(), [FakeOutput()])
    prev = Idle()
    t = SetupTest("sweep", prev, now=0.0)
    assert t.states(show, 1.0)
    assert t.states(show, SetupTest.LIMIT_S + 1) == {}     # the previous source's (dark idle)


def test_leaving_the_test_step_stops_the_test(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    client.post("/api/setup", json={"action": "goto", "step": "test"})
    client.post("/api/setup/test", json={"mode": "sweep"})
    client.post("/api/setup", json={"action": "goto", "step": "fixtures"})
    assert show.source is eng


def test_save_step_saves_a_venue_and_lands_on_live(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    client.post("/api/setup/fixtures", json={"items": [{**PAR, "count": 2}]})
    client.post("/api/setup/test", json={"mode": "sweep"})
    r = client.post("/api/setup/finish", json={"name": "Basement party"})
    assert r.status_code == 200
    body = r.json()
    assert body["done"] and not body["first_run"] and body["venue"] == "basement-party"
    assert show.source is eng
    data = json.loads((tmp_path / "venues" / "basement-party.json").read_text())
    assert len(data["patch"]["fixtures"]) == 2
    assert venues.current == "basement-party"
    assert json.loads((tmp_path / "setup.json").read_text())["done"] is True


def test_finish_without_a_name_saves_no_venue(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    r = client.post("/api/setup/finish", json={}).json()
    assert r["done"] and r["venue"] == "" and venues.list() == []


def test_setup_never_arms_fog_or_lasers(tmp_path):
    show, eng, flow, venues, client = rig(tmp_path)
    client.post("/api/setup/fixtures", json={"items": [PAR]})
    client.post("/api/setup/finish", json={"name": "Hall"})
    assert eng.settings.fog is False and eng.settings.laser is False
