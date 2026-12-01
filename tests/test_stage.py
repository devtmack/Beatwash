"""Stage view: fixture kinds, placement saved with the show, and positions driving chases."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from beatwash.engine.effects import Ctx, LIBRARY
from beatwash.engine.music import MusicState
from beatwash.fixtures import ProfileLibrary, fixture_kind
from beatwash.outputs import FakeOutput
from beatwash.patch import DEFAULT_STAGE, Patch
from beatwash.server import create_app
from beatwash.show import Show

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def test_kinds_from_categories_and_names():
    assert fixture_kind(["Color Changer"], "Flat PAR 7x18W RGBWA+UV") == "par"
    assert fixture_kind(["Color Changer"], "LED Wash Bar 9x4W RGBW") == "bar"
    assert fixture_kind(["Pixel Bar"], "Strip") == "bar"
    assert fixture_kind(["Moving Head"], "Spot 60") == "moving_head"
    assert fixture_kind(["Effect"], "CS-1000RGB", hazard="laser") == "laser"
    assert fixture_kind(["Smoke"], "Fog 900", hazard="fog") == "fog"
    assert fixture_kind(["Hazer"], "Faze machine", hazard="haze") == "hazer"
    assert fixture_kind(["Strobe"], "Atomic") == "strobe"
    assert fixture_kind([], "Mystery box") == "generic"


def test_built_in_profiles_have_a_kind():
    lib = ProfileLibrary()
    kinds = {p.key: p.to_summary()["kind"] for p in lib.profiles.values()}
    assert kinds["shehds-par-7x18-rgbwauv"] == "par"
    assert kinds["endyshow-bar-9x4-rgbw"] == "bar"
    assert lib.get("shehds-par-7x18-rgbwauv").to_summary()["shape"]["beam"] == 40


def test_old_show_files_load_with_auto_placement():
    p = Patch.load(RIG)
    assert p.stage == DEFAULT_STAGE
    f = p.fixtures[0]
    assert f.mount == "" and f.z is None and f.aim_tilt is None and f.aim_pan == 0


def test_placement_round_trips_and_is_cleaned():
    data = json.loads(RIG.read_text())
    data["stage"] = {"width": 12, "depth": 999, "truss_height": "x"}
    data["fixtures"][0].update(mount="stand", z=2.4, aim_pan=-90, aim_tilt=30, from_the_future=True)
    data["fixtures"][1].update(mount="ceiling", z=99)
    p = Patch.from_dict(data)
    assert p.stage["width"] == 12 and p.stage["depth"] == 30.0 and p.stage["truss_height"] == DEFAULT_STAGE["truss_height"]
    a, b = p.fixtures[0], p.fixtures[1]
    assert (a.mount, a.z, a.aim_pan, a.aim_tilt) == ("stand", 2.4, 270.0, 30.0)
    assert b.mount == "" and b.z == 15.0
    again = Patch.from_dict(json.loads(json.dumps(p.to_dict())))
    assert again.to_dict() == p.to_dict()


def make_client(tmp_path):
    lib = ProfileLibrary()
    show = Show(Patch.load(RIG), lib, [FakeOutput()], show_path=tmp_path / "show.json")
    return show, TestClient(create_app(show, tmp_path / "profiles"))


def test_dragging_on_the_stage_saves_and_reorders_chases(tmp_path):
    show, c = make_client(tmp_path)
    st = c.get("/api/state").json()
    assert st["order"][0] == "par-1"
    fixtures = st["show"]["fixtures"]
    for f in fixtures:
        if f["id"] == "par-1":
            f.update(x=0.9, mount="truss")      # dragged across to the right
    stage = dict(st["show"]["stage"], width=10)
    r = c.put("/api/patch", json={"name": "TMack rig", "stage": stage, "fixtures": fixtures}).json()
    assert r["ok"]
    assert r["order"].index("par-1") > r["order"].index("par-3")
    assert r["show"]["stage"]["width"] == 10
    saved = json.loads((tmp_path / "show.json").read_text())
    assert saved["stage"]["width"] == 10
    assert next(f for f in saved["fixtures"] if f["id"] == "par-1")["mount"] == "truss"
    # The Patch table sends fixtures only: the room must survive that.
    r = c.put("/api/patch", json={"name": "TMack rig", "fixtures": fixtures}).json()
    assert r["show"]["stage"]["width"] == 10


def test_profiles_in_state_carry_kind_for_the_models(tmp_path):
    show, c = make_client(tmp_path)
    profs = {p["key"]: p for p in c.get("/api/state").json()["profiles"]}
    assert profs["endyshow-bar-9x4-rgbw"]["kind"] == "bar"


def test_real_spacing_shapes_the_wave():
    """Positions are continuous, so a wave reaches fixtures by real distance, not just rank."""
    m = MusicState(beat=0.0, bpm=128, playing=True)
    even = Ctx(n=3, xs=[0.0, 0.5, 1.0], groups=[[]] * 3, music=m, palette=[(1, 1, 1)])
    bunched = Ctx(n=3, xs=[0.0, 0.1, 1.0], groups=[[]] * 3, music=m, palette=[(1, 1, 1)])
    fx = LIBRARY["wave"]
    assert fx.fn(even, dict(fx.defaults))[1] != fx.fn(bunched, dict(fx.defaults))[1]
