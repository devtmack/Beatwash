"""Fixture profile checks (``python -m beatwash.catalog --check``)."""

import json

import pytest

from beatwash.catalog import __main__ as catalog_cli
from beatwash.catalog import qlc as qlc_conv
from beatwash.catalog.check import own_profiles, problems
from beatwash.fixtures import parse_profile

# Beatwash's own profiles that still have a known problem, and why it isn't fixed yet.
KNOWN = {
    "beatwash:chauvet-dj/gigbar-bridge-ils": "Chauvet's spec sheet gives no pan/tilt range for its heads",
}


def test_own_profiles_have_no_new_problems():
    found = {key: problems(key, json.loads(path.read_text(encoding="utf-8"))) for key, path in own_profiles()}
    assert len(found) >= 14                     # the four built-ins and the ten GigBARs
    assert {k: v for k, v in found.items() if v and k not in KNOWN} == {}
    assert all(found[k] for k in KNOWN), "a known problem is fixed: take it off KNOWN"


def test_tylers_movers_can_be_aimed():
    for key, path in own_profiles():
        if key.startswith("beatwash:chauvet-dj/gigbar-move"):
            p = parse_profile(key.split("/")[-1], json.loads(path.read_text(encoding="utf-8")))
            assert p.shape()["pan_max"] == 540 and p.shape()["tilt_max"] == 180, key


RGB = {"Red": {"capability": {"type": "ColorIntensity", "color": "Red"}},
       "Green": {"capability": {"type": "ColorIntensity", "color": "Green"}},
       "Blue": {"capability": {"type": "ColorIntensity", "color": "Blue"}}}


def prof(channels, modes, categories=("Color Changer",), physical=None):
    return {"name": "T", "manufacturer": "T", "categories": list(categories), "physical": physical or {},
            "availableChannels": channels, "modes": modes}


def test_a_clean_profile_has_no_problems():
    assert problems("t", prof(RGB, [{"name": "3-channel", "channels": ["Red", "Green", "Blue"]}])) == []


@pytest.mark.parametrize("data, says", [
    (prof(RGB, [{"name": "4-channel", "channels": ["Red", "Green", "Blue"]}]), "name says 4 channels but it lists 3"),
    (prof(RGB, [{"name": "Big", "channels": ["Red", "Green", "Blue"] * 171}]), "513 channels won't fit"),
    (prof(RGB, [{"name": "Empty", "channels": []}]), "has no channels"),
    (prof(RGB, [{"name": "A", "channels": ["Red", "Green", "Blue", "Amber"]}]), "aren't defined: Amber"),
    (prof({**RGB, "Red Channel": {"capability": {"type": "ColorIntensity", "color": "Red"}}},
          [{"name": "A", "channels": ["Red", "Green", "Blue", "Red Channel"]}]), "'Red' and 'Red Channel' are both red"),
    (prof({**RGB, "White": {"capability": {"type": "ColorIntensity", "color": "Red"}}},
          [{"name": "A", "channels": ["Red", "Green", "Blue", "White"]}]), "'Red' and 'White' are both red"),
    (prof({"Red": RGB["Red"], "Green": RGB["Green"]}, [{"name": "A", "channels": ["Red", "Green"]}]),
     "has green and red but no blue"),
    (prof({**RGB, "Dimmer fine": {"fineOf": "Dimmer", "capability": {"type": "Intensity"}},
           "Dimmer": {"capability": {"type": "Intensity"}}},
          [{"name": "A", "channels": ["Red", "Green", "Blue", "Dimmer fine"]}]), "'Dimmer fine' has no 'Dimmer'"),
    (prof({"Strobe": {"capabilities": [{"dmxRange": [0, 10], "type": "ShutterStrobe", "shutterEffect": "Open"},
                                       {"dmxRange": [10, 255], "type": "ShutterStrobe", "shutterEffect": "Strobe"}]}},
          [{"name": "A", "channels": ["Strobe"]}]), "overlapping DMX ranges 0-10 and 10-255"),
    (prof(RGB, [{"name": "A", "channels": ["Red", "Green", "Blue"]}, {"name": "A", "channels": ["Red", "Green", "Blue"]}]),
     "2 modes are called 'A'"),
    (prof({"Pan": {"capability": {"type": "Pan"}}, "Tilt": {"capability": {"type": "Tilt"}}},
          [{"name": "A", "channels": ["Pan", "Tilt"]}], categories=["Moving Head"]), "no panMax or tiltMax"),
])
def test_each_mistake_is_found(data, says):
    found = problems("t", data)
    assert any(says in p for p in found), found


def test_parts_of_a_multi_part_fixture_are_not_mistakes():
    """A GigBAR's two PARs each have a red, and its white and UV strobe panels each a dimmer."""
    chans = {f"Par {i} {c}": {"capability": {"type": "ColorIntensity", "color": c}} for i in (1, 2) for c in ("Red", "Green", "Blue")}
    chans.update({k: {"capability": {"type": "Intensity"}} for k in ("White Strobe Dimmer", "UV Strobe Dimmer")})
    chans.update({k: {"capability": {"type": "ColorIntensity", "color": "White"}} for k in ("Warm White", "Cold White")})
    assert problems("t", prof(chans, [{"name": "A", "channels": list(chans)}])) == []
    focus = {"focus": {"panMax": 540, "tiltMax": 270}}
    mover = prof({"Pan": {"capability": {"type": "Pan"}}}, [{"name": "A", "channels": ["Pan"]}], ["Moving Head"], focus)
    assert problems("t", mover) == []


QXF_MOVER = """<?xml version="1.0" encoding="UTF-8"?>
<FixtureDefinition xmlns="http://www.qlcplus.org/FixtureDefinition">
 <Manufacturer>Test</Manufacturer><Model>Spot</Model><Type>Moving Head</Type>
 <Channel Name="Pan"><Group Byte="0">Pan</Group></Channel>
 <Channel Name="Tilt"><Group Byte="0">Tilt</Group></Channel>
 <Mode Name="2 Channel"><Channel Number="0">Pan</Channel><Channel Number="1">Tilt</Channel></Mode>
 <Mode Name="2 Channel"><Channel Number="0">Tilt</Channel><Channel Number="1">Pan</Channel></Mode>
 <Physical><Focus Type="Head" PanMax="540" TiltMax="265"/></Physical>
</FixtureDefinition>"""


def test_qlc_import_keeps_the_pan_tilt_range_and_every_mode():
    data = qlc_conv.convert(QXF_MOVER)
    assert data["physical"]["focus"] == {"panMax": 540, "tiltMax": 265}
    assert [m["name"] for m in data["modes"]] == ["2 Channel", "2 Channel (2)"]
    assert problems("t", data) == []


def test_cli_reports_and_fails_on_own_problems(capsys):
    code = catalog_cli.main(["--check"])
    out = capsys.readouterr().out
    assert "ok   shehds-par-7x18-rgbwauv" in out and "Imported library" in out
    assert code == (1 if KNOWN else 0)
