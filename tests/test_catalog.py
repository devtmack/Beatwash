"""The bundled fixture library: conversion, search, safety and adding to a show."""

import gzip
import json
import re

import pytest
from fastapi.testclient import TestClient

from beatwash.catalog import Catalog, profile_key
from beatwash.catalog import ofl as ofl_conv
from beatwash.catalog import qlc as qlc_conv
from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.render import LightState, render_mode
from beatwash.server import create_app
from beatwash.show import Show


@pytest.fixture(scope="module")
def cat():
    c = Catalog()
    assert c.available, "beatwash/catalog/fixtures.json.gz is missing; run python -m beatwash.catalog.build"
    return c


def find(cat, q, **kw):
    return cat.search(q, **kw)["results"]


# ------------------------------------------------------------------ the library itself
def test_library_is_big_and_from_both_sources(cat):
    info = cat.info()
    assert info["total"] > 2000
    assert info["counts"]["ofl"] > 600 and info["counts"]["qlc"] > 1000
    cats = dict(info["categories"])
    for needed in ("Color Changer", "Moving Head", "Pixel Bar", "Laser", "Smoke", "Hazer", "Strobe"):
        assert cats.get(needed, 0) >= 10, needed
    assert "MIT" in info["licenses"]["ofl"] and "Apache" in info["licenses"]["qlc"]


def test_every_fixture_parses_and_renders(cat):
    states = [LightState(), LightState(1.0, (1, 0, 0), strobe_hz=6), LightState(0.4, (0.3, 0.5, 1.0), white=0.2)]
    for e in cat._load()["fixtures"]:
        prof = cat.profile(e["id"])
        p = parse_profile(profile_key(e["id"]), prof)
        assert [m.footprint for m in p.modes] == [m["channels"] for m in e["modes"]]
        for m in p.modes:
            assert 0 < m.footprint <= 512
            for st in states:
                out = render_mode(m, st)
                assert len(out) == m.footprint


def test_ofl_mode_names_match_channel_counts(cat):
    """OFL names most modes "10-channel"/"10ch"; the flattened profile must agree."""
    checked = 0
    for e in cat._load()["fixtures"]:
        if e["source"] != "ofl":
            continue
        for m, raw in zip(e["modes"], cat.profile(e["id"])["modes"]):
            hit = re.match(r"^(\d+)\s*-?\s*(ch|channel)", raw["name"], re.I)
            if hit:
                checked += 1
                assert int(hit.group(1)) == m["channels"], (e["id"], raw["name"])
    assert checked > 500


# ------------------------------------------------------------------ search
def test_search_finds_tylers_par(cat):
    res = find(cat, "shehds 7x18")
    assert res and all(r["manufacturer"].lower() == "shehds" for r in res)
    assert any(10 in [m["channels"] for m in r["modes"]] for r in res)


MULTI_PART_LASER_BARS = {"ofl:chauvet-dj/gigbar-2", "qlc:Eurolite/Eurolite-LED-KLS-Laser-Bar-FX-Light-Set"}


def test_search_by_channel_count_and_category(cat):
    res = cat.search("10ch", category="Color Changer", limit=500)["results"]
    assert res and all(any(m["channels"] == 10 for m in r["modes"]) for r in res)
    assert all("Color Changer" in r["categories"] for r in res)
    lasers = cat.search("", category="Laser", limit=500)["results"]
    # Every "Laser" fixture is a laser hazard, except multi-part bars (a GigBAR 2) whose
    # lights Beatwash drives while it holds their built-in laser off.
    assert len(lasers) > 20 and all(r["hazard"] == "laser" for r in lasers
                                    if r["id"] not in MULTI_PART_LASER_BARS
                                    and not r["id"].startswith("beatwash:chauvet-dj/gigbar"))


def test_search_ignores_punctuation(cat):
    assert find(cat, "rgbwauv")
    assert find(cat, "RGBWA+UV")


# ------------------------------------------------------------------ fixture model on real profiles
def test_library_shehds_par_agrees_with_builtin_profile(cat):
    """The reference rig's PAR in the OFL matches the hand-written profile, channel for channel."""
    oid = "ofl:shehds/led-flat-par-7x18w-rgbwa-uv-light"
    p = parse_profile("x", cat.profile(oid)).mode("10ch")
    mine = ProfileLibrary().get("shehds-par-7x18-rgbwauv").mode("10ch")
    # channel 10 switches between speed and color presets with channel 9; both are held at 0
    assert [c.role for c in p.channels][:9] == [c.role for c in mine.channels][:9]
    st = LightState(intensity=1.0, color=(1, 0, 0))
    assert render_mode(p, st)[:7] == render_mode(mine, st)[:7]


def test_mover_color_wheel_follows_color():
    prof = {"name": "Spot", "categories": ["Moving Head"], "availableChannels": {
        "Pan": {"fineChannelAliases": ["Pan fine"], "capability": {"type": "Pan", "angleStart": "0deg", "angleEnd": "540deg"}},
        "Dimmer": {"capability": {"type": "Intensity"}},
        "Color": {"capabilities": [
            {"dmxRange": [0, 9], "type": "WheelSlot", "slotNumber": 1},
            {"dmxRange": [10, 19], "type": "WheelSlot", "slotNumber": 2},
            {"dmxRange": [20, 29], "type": "WheelSlot", "slotNumber": 3},
            {"dmxRange": [30, 255], "type": "WheelRotation"}]}},
        "wheels": {"Color": {"slots": [{"type": "Open"}, {"type": "Color", "name": "Red", "colors": ["#ff0000"]},
                                       {"type": "Color", "name": "Blue", "colors": ["#0000ff"]}]}},
        "modes": [{"name": "5ch", "channels": ["Pan", "Pan fine", "Dimmer", "Color"]}]}
    flat = ofl_conv.normalize(prof, "Test")
    m = parse_profile("spot", flat).mode("5ch")
    assert [c.role for c in m.channels] == ["pan", "pan_fine", "intensity", "color_wheel"]
    assert m.channels[3].default == 0                              # open slot
    out = render_mode(m, LightState(1.0, (1, 0, 0), pan=0.5))
    assert 10 <= out[3] <= 19                                      # red slot
    assert 20 <= render_mode(m, LightState(1.0, (0, 0.1, 1)))[3] <= 29
    assert render_mode(m, LightState(1.0, (1, 1, 1)))[3] <= 9      # white -> open
    assert (out[0] << 8 | out[1]) == 32768                         # 16-bit pan, centered


def test_combined_dimmer_strobe_channel_dims_inside_its_range():
    prof = {"name": "D", "categories": ["Color Changer"], "availableChannels": {
        "Dimmer/Strobe": {"capabilities": [
            {"dmxRange": [0, 7], "type": "ShutterStrobe", "shutterEffect": "Closed"},
            {"dmxRange": [8, 134], "type": "Intensity", "brightnessStart": "0%", "brightnessEnd": "100%"},
            {"dmxRange": [135, 239], "type": "ShutterStrobe", "shutterEffect": "Strobe"},
            {"dmxRange": [240, 255], "type": "ShutterStrobe", "shutterEffect": "Open"}]},
        "Red": {"capability": {"type": "ColorIntensity", "color": "Red"}}},
        "modes": [{"name": "2ch", "channels": ["Dimmer/Strobe", "Red"]}]}
    m = parse_profile("d", prof).mode("2ch")
    assert m.channels[0].role == "intensity"
    assert render_mode(m, LightState(1.0, (1, 0, 0)))[0] == 134
    assert render_mode(m, LightState(0.5, (1, 0, 0)))[0] == 71


def test_strobe_uses_stated_speeds():
    prof = {"name": "S", "categories": ["Strobe"], "availableChannels": {
        "Shutter": {"capabilities": [
            {"dmxRange": [0, 4], "type": "ShutterStrobe", "shutterEffect": "Open"},
            {"dmxRange": [5, 255], "type": "ShutterStrobe", "shutterEffect": "Strobe", "speedStart": "0Hz", "speedEnd": "20Hz"}]}},
        "modes": [{"name": "1ch", "channels": ["Shutter"]}]}
    m = parse_profile("s", prof).mode("1ch")
    assert render_mode(m, LightState(1.0))[0] == 0
    assert render_mode(m, LightState(1.0, strobe_hz=10))[0] == 130
    assert render_mode(m, LightState(1.0, strobe_hz=20))[0] == 255


def test_ofl_matrix_template_channels_expand():
    prof = {"name": "Bar", "categories": ["Pixel Bar"], "matrix": {"pixelCount": [3, 1, 1]},
            "availableChannels": {"Dimmer": {"capability": {"type": "Intensity"}}},
            "templateChannels": {
                "Red $pixelKey": {"capability": {"type": "ColorIntensity", "color": "Red"}},
                "Green $pixelKey": {"capability": {"type": "ColorIntensity", "color": "Green"}}},
            "modes": [{"name": "7ch", "channels": ["Dimmer", {
                "insert": "matrixChannels", "repeatFor": "eachPixelXYZ", "channelOrder": "perPixel",
                "templateChannels": ["Red $pixelKey", "Green $pixelKey"]}]}]}
    flat = ofl_conv.normalize(prof, "Test")
    assert flat["modes"][0]["channels"] == ["Dimmer", "Red 1", "Green 1", "Red 2", "Green 2", "Red 3", "Green 3"]
    m = parse_profile("bar", flat).mode("7ch")
    assert m.heads == [[1, 2], [3, 4], [5, 6]]
    assert list(render_mode(m, LightState(1.0, (1, 0, 0)))) == [255, 255, 0, 255, 0, 255, 0]


QXF_FOG = """<?xml version="1.0" encoding="UTF-8"?>
<FixtureDefinition xmlns="http://www.qlcplus.org/FixtureDefinition">
 <Manufacturer>Test</Manufacturer><Model>Fogger 1</Model><Type>Smoke</Type>
 <Channel Name="Fog"><Group Byte="0">Intensity</Group></Channel>
 <Channel Name="Red" Preset="IntensityRed"/>
 <Mode Name="2 Channel"><Channel Number="0">Fog</Channel><Channel Number="1">Red</Channel></Mode>
</FixtureDefinition>"""

QXF_LASER = """<?xml version="1.0" encoding="UTF-8"?>
<FixtureDefinition xmlns="http://www.qlcplus.org/FixtureDefinition">
 <Manufacturer>Test</Manufacturer><Model>Party Laser RGB</Model><Type>Effect</Type>
 <Channel Name="Mode"><Group Byte="0">Intensity</Group></Channel>
 <Channel Name="Shutter"><Group Byte="0">Shutter</Group>
  <Capability Min="0" Max="9">Shutter open</Capability>
  <Capability Min="10" Max="255" Preset="StrobeFreqRange" Res1="1" Res2="25">Strobe 1-25Hz</Capability>
 </Channel>
 <Mode Name="2 Channel"><Channel Number="0">Mode</Channel><Channel Number="1">Shutter</Channel></Mode>
</FixtureDefinition>"""


def test_fog_pump_never_follows_light_level():
    p = parse_profile("fog", qlc_conv.convert(QXF_FOG))
    assert p.hazard == "fog"
    m = p.mode("2 Channel")
    assert [c.role for c in m.channels] == ["fog", "red"]
    assert render_mode(m, LightState(1.0, (1, 0, 0)))[0] == 0


def test_qlc_shutter_text_and_hz():
    m = parse_profile("l", qlc_conv.convert(QXF_LASER)).mode("2 Channel")
    sh = m.channels[1]
    assert sh.role == "strobe" and sh.default == 0
    assert render_mode(m, LightState(1.0, strobe_hz=13))[1] == 132


# ------------------------------------------------------------------ show + server
def test_lasers_output_zero_whatever_the_show_asks(tmp_path):
    lib = ProfileLibrary([tmp_path])
    lib.add("party-laser", qlc_conv.convert(QXF_LASER), tmp_path)
    assert lib.get("party-laser").hazard == "laser"     # named a laser, though filed as "Effect"
    patch = Patch([PatchedFixture("laser-1", "Laser", "party-laser", "2 Channel", 1, 1)])

    class Full:
        def states(self, show, now):
            return {"laser-1": LightState(1.0, (1, 1, 1), strobe_hz=10)}

        def describe(self):
            return {"name": "full"}
    show = Show(patch, lib, [FakeOutput()])
    show.set_source(Full())
    assert bytes(show.compute(0.0)[1][:2]) == b"\x00\x00"


def test_add_library_fixture_through_api(tmp_path, cat):
    lib = ProfileLibrary([tmp_path])
    show = Show(Patch([]), lib, [FakeOutput()])
    client = TestClient(create_app(show, tmp_path, catalog=cat))
    r = client.get("/api/catalog", params={"q": "shehds 7x18 10ch"}).json()
    assert r["total"] >= 1
    cid = r["results"][0]["id"]
    d = client.get("/api/catalog/fixture", params={"id": cid}).json()
    assert any(len(m["channels"]) == 10 for m in d["profile"]["modes"])
    mode = next(m["name"] for m in d["profile"]["modes"] if len(m["channels"]) == 10)
    r = client.post("/api/fixtures", json={"catalog": cid, "mode": mode, "count": 4, "groups": ["PARs"]}).json()
    assert r["ok"] and len(r["added"]) == 4
    assert [f["address"] for f in r["show"]["fixtures"]] == [1, 11, 21, 31]
    assert (tmp_path / f"{profile_key(cid)}.json").exists()
    again = client.get("/api/catalog", params={"q": "shehds 7x18 10ch"}).json()["results"]
    assert next(x for x in again if x["id"] == cid)["installed"]
    # profiles installed from the library survive a restart
    assert profile_key(cid) in ProfileLibrary([tmp_path]).profiles
    assert client.get("/api/catalog/fixture", params={"id": "nope"}).status_code == 404


def test_ofl_pan_and_tilt_ranges_come_from_the_channel_angles():
    """Most OFL heads give their range on the Pan and Tilt channels, not in physical.focus."""
    prof = {"name": "Head", "categories": ["Moving Head"], "physical": {"focus": {"type": "Spot"}},
            "availableChannels": {
                "Pan": {"capability": {"type": "Pan", "angleStart": "0deg", "angleEnd": "540deg"}},
                "Tilt": {"capability": {"type": "Tilt", "angleStart": "-135deg", "angleEnd": "135deg"}}},
            "modes": [{"name": "2ch", "channels": ["Pan", "Tilt"]}]}
    shape = parse_profile("h", ofl_conv.normalize(prof, "Test")).shape()
    assert shape["pan_max"] == 540 and shape["tilt_max"] == 270
    prof["physical"]["focus"] = {"panMax": 630, "tiltMax": 265}         # a stated range wins
    shape = parse_profile("h", ofl_conv.normalize(prof, "Test")).shape()
    assert shape["pan_max"] == 630 and shape["tilt_max"] == 265


def test_the_catalog_knows_most_moving_heads_ranges(cat):
    """Aiming moving heads uses their real pan and tilt; 540/270 is only the fallback."""
    heads = with_range = 0
    for e in json.loads(gzip.decompress(cat.path.read_bytes()))["fixtures"]:
        p = parse_profile("x", json.loads(e["profile"]) if isinstance(e["profile"], str) else e["profile"])
        if p.kind == "moving_head":
            heads += 1
            with_range += "pan_max" in p.shape() and "tilt_max" in p.shape()
    assert heads > 500 and with_range / heads > 0.8, (with_range, heads)
