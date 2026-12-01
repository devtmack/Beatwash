"""Venue profiles: save, load, duplicate, rename, delete, export and import a whole rig."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwash.engine.core import LiveEngine, Settings
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.server import create_app
from beatwash.show import Show
from beatwash.venues import FORMAT, VenueStore

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
CUSTOM = {"name": "Club dimmer", "categories": ["Dimmer"],
          "availableChannels": {"Dimmer": {"capability": {"type": "Intensity"}}},
          "modes": [{"name": "1ch", "channels": ["Dimmer"]}]}


class FakeMidi:
    def __init__(self):
        self.selected = {"APC mini": "akai-apc-mini"}
        self.applied = None

    def apply_presets(self, presets):
        self.applied = presets
        self.selected = dict(presets)


def setup(tmp_path):
    profiles = tmp_path / "profiles"
    lib = ProfileLibrary([profiles])
    show = Show(Patch.load(RIG), lib, [FakeOutput()], show_path=tmp_path / "show.json")
    eng = LiveEngine({}, Settings(), seed=1)
    midi = FakeMidi()
    store = VenueStore(tmp_path / "venues", show, engine=eng, midi=midi, user_profile_dir=profiles)
    client = TestClient(create_app(show, profiles, engine=eng, midi=None, venues=store))
    return show, eng, midi, store, client


def test_save_captures_the_whole_rig(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    eng.settings.look = "Sunset"
    eng.settings.energy = "peak"
    eng.settings.groups = {"Bars": 0.4}
    r = client.post("/api/venues", json={"name": "The Basement"})
    assert r.status_code == 200
    vid = r.json()["id"]
    assert vid == "the-basement" and r.json()["current"] == vid
    data = json.loads((tmp_path / "venues" / f"{vid}.json").read_text())
    assert data["format"] == FORMAT and data["name"] == "The Basement"
    assert len(data["patch"]["fixtures"]) == 6 and "stage" in data["patch"]
    assert data["engine"] == {"look": "Sunset", "energy": "peak", "speed": 1.0, "fills": True,
                              "groups": {"Bars": 0.4}}
    assert data["midi"] == {"presets": {"APC mini": "akai-apc-mini"}}


def test_load_restores_patch_engine_and_midi(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    eng.settings.groups = {"PARs": 0.5}
    vid = client.post("/api/venues", json={"name": "Small room"}).json()["id"]
    # change everything, then load the venue back
    patch = Patch.from_dict(show.patch.to_dict())
    patch.fixtures = patch.fixtures[:2]
    show.set_patch(patch)
    eng.settings.groups = {"Bars": 0.1}
    eng.settings.look = "Sunset"
    midi.selected = {}
    r = client.post(f"/api/venues/{vid}/load")
    assert r.status_code == 200
    assert len(show.patch.fixtures) == 6
    assert json.loads((tmp_path / "show.json").read_text())["fixtures"][5]["id"] == "par-4"
    assert eng.settings.groups == {"PARs": 0.5}       # Bars back to full
    assert eng.settings.look == "Deep ocean"
    assert midi.applied == {"APC mini": "akai-apc-mini"}


def test_venues_never_carry_arming_or_momentary_state(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    eng.settings.fog = True
    eng.settings.laser = True
    eng.settings.strobe = True
    eng.settings.color = "#ff0000"
    vid = client.post("/api/venues", json={"name": "Armed"}).json()["id"]
    data = json.loads((tmp_path / "venues" / f"{vid}.json").read_text())
    assert set(data["engine"]) == {"look", "energy", "speed", "fills", "groups"}
    # a hand-edited file that tries to arm things is ignored on import and load
    data["engine"].update({"fog": True, "laser": True, "strobe": True, "blackout": True})
    data["name"] = "Sneaky"
    eng.settings.fog = eng.settings.laser = eng.settings.strobe = False
    r = client.post("/api/venues/import", json=data)
    assert r.status_code == 200
    client.post(f"/api/venues/{r.json()['id']}/load")
    st = eng.settings
    assert not (st.fog or st.laser or st.strobe or st.blackout)
    assert not show.killed


def test_load_keeps_kill(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    vid = client.post("/api/venues", json={"name": "Hall"}).json()["id"]
    show.killed = True
    client.post(f"/api/venues/{vid}/load")
    assert show.killed


def test_duplicate_rename_delete(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    vid = client.post("/api/venues", json={"name": "Bar"}).json()["id"]
    dup = client.post(f"/api/venues/{vid}/duplicate", json={}).json()["id"]
    assert dup == "bar-copy"
    assert client.put(f"/api/venues/{dup}", json={"name": "Bar upstairs"}).status_code == 200
    names = {v["id"]: v["name"] for v in client.get("/api/venues").json()["venues"]}
    assert names == {"bar": "Bar", "bar-copy": "Bar upstairs"}
    # same name again gets its own file rather than overwriting
    assert client.post("/api/venues", json={"name": "Bar"}).json()["id"] == "bar-2"
    # saving over an existing venue keeps its id
    assert client.post("/api/venues", json={"name": "Bar", "id": "bar"}).json()["id"] == "bar"
    assert client.delete("/api/venues/bar-copy").status_code == 200
    assert client.delete("/api/venues/bar-copy").status_code == 404
    assert client.post("/api/venues", json={"name": "  "}).status_code == 400


def test_bad_ids_are_refused(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    assert client.post("/api/venues/..%2Fshow/load").status_code == 404
    assert client.get("/api/venues/Nope/export").status_code == 404


def test_export_import_carries_custom_profiles(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    show.library.add("club-dimmer", CUSTOM, tmp_path / "profiles")
    patch = Patch.from_dict(show.patch.to_dict())
    patch.fixtures.append(type(patch.fixtures[0])(id="dim-1", name="Dimmer", profile="club-dimmer",
                                                  mode="1ch", universe=1, address=100))
    show.set_patch(patch)
    vid = client.post("/api/venues", json={"name": "Club"}).json()["id"]
    r = client.get(f"/api/venues/{vid}/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    exported = r.json()
    assert "club-dimmer" in exported["profiles"]

    # a fresh laptop without the custom profile
    other = tmp_path / "other"
    other.mkdir()
    show2, eng2, midi2, store2, client2 = setup(other)
    assert "club-dimmer" not in show2.library.profiles
    r = client2.post("/api/venues/import", json=exported)
    assert r.status_code == 200, r.text
    assert "club-dimmer" in show2.library.profiles
    assert (other / "profiles" / "club-dimmer.json").exists()
    assert client2.post(f"/api/venues/{r.json()['id']}/load").status_code == 200
    assert any(f.profile == "club-dimmer" for f in show2.patch.fixtures)


def test_import_rejects_junk(tmp_path):
    show, eng, midi, store, client = setup(tmp_path)
    assert client.post("/api/venues/import", json={"name": "x"}).status_code == 400
    bad = {"format": FORMAT, "version": 1, "name": "Broken",
           "patch": {"fixtures": [{"id": "a", "name": "A", "profile": "missing", "mode": "x",
                                   "universe": 1, "address": 1}]}}
    assert client.post("/api/venues/import", json=bad).status_code == 400
    assert client.post("/api/venues/import", json={**bad, "version": 99}).status_code == 400
    assert client.get("/api/venues").json()["venues"] == []


def test_page_is_served(tmp_path):
    *_, client = setup(tmp_path)
    r = client.get("/venues")
    assert r.status_code == 200 and "venues.js" in r.text


def test_midi_apply_presets(tmp_path):
    pytest.importorskip("mido")
    from test_midi import setup as midi_setup
    show, eng, m, port, be = midi_setup(tmp_path)
    m.apply_presets({"APC mini": "akai-apc-mini", "Unplugged": "novation-launchpad-x", "Other": "nope"})
    assert m.selected == {"APC mini": "akai-apc-mini", "Unplugged": "novation-launchpad-x"}
    assert json.loads((tmp_path / "midi.json").read_text())["presets"] == m.selected
    m.apply_presets({})
    assert m.selected == {}
