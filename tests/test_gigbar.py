# SPDX-License-Identifier: GPL-3.0-or-later
"""Multi-part bars (Chauvet GigBARs): PARs, derbies, a strobe panel and a laser on one bar.

Beatwash drives the lights like any fixture, holds a built-in laser off whatever the look,
lights the strobe panel only with white in the look, and holds the bar dark in an
auto-show mode, where it could start its own laser."""

import json

import pytest

from beatwash.catalog import Catalog, profile_key
from beatwash.fixtures import parse_profile
from beatwash.render import LightState, render_mode

RED = LightState(intensity=1.0, color=(1.0, 0.0, 0.0))
WHITE_HALF = LightState(intensity=0.5, color=(1.0, 1.0, 1.0))


@pytest.fixture(scope="module")
def cat():
    c = Catalog()
    assert c.available
    return c


def prof(cat, cid):
    return parse_profile(profile_key(cid), cat.profile(cid))


def values(mode, state):
    return dict(zip([c.key for c in mode.channels], render_mode(mode, state)))


@pytest.mark.parametrize("cid", ["ofl:chauvet-dj/gigbar-2", "qlc:Chauvet/Chauvet-GigBAR-Move"])
def test_gigbar_is_a_bar_not_a_laser(cat, cid):
    p = prof(cat, cid)
    assert p.hazard == "" and p.laser_part and p.kind == "bar"


def test_gigbar_2_lights_its_pars_and_never_its_laser(cat):
    m = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("23ch")
    v = values(m, RED)
    assert v["Par 1 Red"] == 255 and v["Par 2 Red"] == 255 and v["Par 1 Shutter"] > 0
    for state in (RED, WHITE_HALF, LightState(intensity=1.0, color=(1, 1, 1), uv=1.0, strobe_hz=10)):
        v = values(m, state)
        assert v["Laser Color"] < 40          # 0-39 is the laser's blackout
        assert v["Laser Strobe"] < 10 and v["Laser Movement Speed"] == 0


def test_strobe_panel_only_lights_with_white(cat):
    m = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("23ch")
    assert values(m, RED)["White Strobe Dimmer"] == 0
    assert values(m, WHITE_HALF)["White Strobe Dimmer"] == 128     # at the fixture's level
    move = prof(cat, "qlc:Chauvet/Chauvet-GigBAR-Move").mode("35-channel")
    assert values(move, RED)["White Strobe Dimmer"] == 0 and values(move, RED)["UV Strobe Dimmer"] == 0


def test_white_stays_in_the_pars_on_the_short_mode(cat):
    m = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("11ch")
    v = values(m, WHITE_HALF)
    assert v["Pars / Derby Red"] == v["Pars / Derby Green"] == v["Pars / Derby Blue"] == 255
    assert v["Red Laser"] == 0 and v["Green Laser"] == 0


def test_gigbar_move_second_par_is_not_dark(cat):
    """QLC+ files Par 2's dimmer as a shutter "Open" range; it is a dimmer."""
    m = prof(cat, "qlc:Chauvet/Chauvet-GigBAR-Move").mode("35-channel")
    v = values(m, RED)
    assert v["Par 2 Red"] == 255 and v["Par 2 Shutter"] == v["Par 1 Shutter"] > 0


def test_auto_show_mode_is_held_dark(cat):
    from beatwash.fixtures import ProfileLibrary
    from beatwash.outputs.fake import FakeOutput
    from beatwash.patch import Patch
    from beatwash.show import Show, Source

    class Bright(Source):
        def states(self, show, now):
            return {f.id: LightState(intensity=1.0, color=(1, 1, 1)) for f in show.patch.fixtures}

    p = prof(cat, "ofl:chauvet-dj/gigbar-2")
    assert not p.part_mode_safe(p.mode("3ch")) and p.part_mode_safe(p.mode("23ch"))
    lib = ProfileLibrary()
    lib.profiles[p.key] = p
    for mode, lit in (("3ch", False), ("23ch", True)):
        patch = Patch.from_dict({"fixtures": [{"id": "gb", "name": "GigBAR", "profile": p.key, "mode": mode,
                                               "universe": 1, "address": 1}]})
        show = Show(patch, lib, [FakeOutput()])
        show.set_source(Bright())
        frames = show.compute(0.0)
        assert any(frames[1][:m_len(p, mode)]) is lit


def m_len(p, mode):
    return p.mode(mode).footprint
