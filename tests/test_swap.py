"""Swapping a fixture's model on the Patch page: the new model takes the old one's place
(address, name, stage spot, groups, aim), cues keep playing on it, and a bigger footprint
that would run into another fixture is refused with a warning, leaving the patch as it was."""

from fastapi.testclient import TestClient

from beatwash.server import create_app

from test_cues import RED, add, rig, stack


def client(tmp_path):
    show, eng, ce = rig(tmp_path)
    return show, eng, ce, TestClient(create_app(show, tmp_path / "profiles", engine=eng))


def fixture(show, fid):
    return next(f for f in show.patch.fixtures if f.id == fid)


def test_swap_keeps_the_place_and_everything_but_the_model(tmp_path):
    show, _, _, c = client(tmp_path)
    f = fixture(show, "par-4")
    f.mount, f.y, f.curve, f.point_at = "truss", 0.4, "soft", "DJ"
    keep = {k: getattr(f, k) for k in ("name", "universe", "address", "groups", "x", "y", "mount", "curve", "point_at")}
    r = c.post("/api/fixtures/par-4/swap", json={"profile": "generic-rgb"})
    assert r.status_code == 200 and r.json()["ok"]
    g = fixture(show, "par-4")
    assert (g.profile, g.mode) == ("generic-rgb", show.library.get("generic-rgb").mode().name)
    assert {k: getattr(g, k) for k in keep} == keep
    assert [x.id for x in show.patch.fixtures] == ["par-1", "par-2", "bar-1", "bar-2", "par-3", "par-4"]


def test_cues_keep_playing_on_the_swapped_fixture(tmp_path):
    show, _, ce, c = client(tmp_path)
    add(ce, "red", {"par-4": RED})
    stack(ce, 1, "red")
    assert c.post("/api/fixtures/par-4/swap", json={"profile": "generic-rgb"}).json()["ok"]
    assert ce.cues["red"].states["par-4"]["color"] == [1.0, 0.0, 0.0], "the cue itself is untouched"
    ce.go(1, now=50.0)
    frame = show.compute(now=50.0)[1]
    assert show.states["par-4"].intensity == 1.0 and tuple(show.states["par-4"].color) == (1.0, 0.0, 0.0)
    assert frame[30:33] == bytes([255, 0, 0]), "red at its old address, in the new model's layout"


def test_a_smaller_or_same_size_model_swaps(tmp_path):
    show, _, _, c = client(tmp_path)
    assert c.post("/api/fixtures/par-1/swap", json={"profile": "endyshow-bar-9x4-rgbw", "mode": "8ch"}).json()["ok"]
    assert c.post("/api/fixtures/bar-2/swap", json={"profile": "shehds-par-7x18-rgbwauv"}).json()["ok"], \
        "the last fixture can grow into free channels"


def test_overlap_is_refused_with_a_warning_and_nothing_changes(tmp_path):
    show, _, _, c = client(tmp_path)
    before = show.patch.to_dict()
    r = c.post("/api/fixtures/bar-1/swap", json={"profile": "shehds-par-7x18-rgbwauv"})
    assert r.status_code == 422 and not r.json()["ok"]
    msg = r.json()["issues"][0]["message"]
    assert "41-50" in msg and "Bar 2" in msg and "smaller mode" in msg
    assert show.patch.to_dict() == before


def test_past_the_end_of_the_universe_is_refused(tmp_path):
    show, _, _, c = client(tmp_path)
    assert c.post("/api/fixtures", json={"profile": "generic-rgb", "address": 508, "name": "Edge"}).json()["ok"]
    fid = next(f.id for f in show.patch.fixtures if f.name == "Edge")
    r = c.post(f"/api/fixtures/{fid}/swap", json={"profile": "shehds-par-7x18-rgbwauv"})
    assert r.status_code == 422 and "past 512" in r.json()["issues"][0]["message"]


def test_bad_swaps(tmp_path):
    _, _, _, c = client(tmp_path)
    assert c.post("/api/fixtures/nope/swap", json={"profile": "generic-rgb"}).status_code == 404
    assert c.post("/api/fixtures/par-1/swap", json={"profile": "generic-rgb", "mode": "99ch"}).status_code == 400
    assert c.post("/api/fixtures/par-1/swap", json={"profile": "nothing"}).status_code == 400
