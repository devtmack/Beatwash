# SPDX-License-Identifier: GPL-3.0-or-later
import math

import pytest

from beatwash.catalog import Catalog
from beatwash.engine.core import LiveEngine
from beatwash.engine.effects import Ctx, Layer
from beatwash.engine.music import MusicState, SimMusic
from beatwash.engine.pixels import stage_pixels
from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch, PatchedFixture
from beatwash.render import LightState, render_mode
from beatwash.show import Show


def catalog_bar():
    return parse_profile("mega", Catalog().profile("ofl:american-dj/mega-bar-rgba"))


def test_catalog_bar_segments_and_endyshow_single_pixel():
    mode = catalog_bar().mode("34ch")
    assert len(mode.pixels) == 8
    assert [p.slots["red"] for p in mode.pixels] == list(range(0, 32, 4))
    assert [p.offset[0] for p in mode.pixels] == sorted(p.offset[0] for p in mode.pixels)
    assert len(ProfileLibrary().get("endyshow-bar-9x4-rgbw").mode("8ch").pixels) == 1
    assert len(ProfileLibrary().get("endyshow-bar-9x4-rgbw").mode("4ch").pixels) == 1


def test_ofl_matrix_import_keeps_geometry_separate_from_dmx_order():
    templates = {role + " $pixelKey": {"capability": {"type": "ColorIntensity", "color": role}}
                 for role in ("Red", "Green", "Blue")}
    data = {"name": "Matrix", "matrix": {"pixelKeys": [[["B", "A"], ["C", "D"]]]},
            "templateChannels": templates,
            "modes": [{"name": "Grid", "channels": [{"insert": "matrixChannels", "repeatFor": "eachPixelABC",
                      "channelOrder": "perChannel", "templateChannels": list(templates)}]}]}
    mode = parse_profile("matrix", data).modes[0]
    assert [pixel.offset for pixel in mode.pixels] == [(0.5, -0.5, 0), (-0.5, -0.5, 0),
                                                       (-0.5, 0.5, 0), (0.5, 0.5, 0)]
    assert mode.pixels[0].slots == {"red": 0, "green": 4, "blue": 8}


def test_position_rotation_and_whole_rig_order():
    lib = ProfileLibrary()
    lib.profiles["mega"] = catalog_bar()
    patch = Patch([PatchedFixture("par", "PAR", "generic-rgb", "3ch", x=0.2),
                   PatchedFixture("bar", "Bar", "mega", "34ch", x=0.5, y=0.4)], stage={"width": 10, "depth": 8})
    points = stage_pixels(patch, lib)
    assert points[0][:2] == ("par", 0)
    bar = [p for p in points if p[0] == "bar"]
    assert len(bar) == 8 and bar[0][2] < 5 < bar[-1][2]
    assert bar[0][3] == pytest.approx(4.8)
    patch.fixtures[1].aim_pan = 180
    assert [p[1] for p in stage_pixels(patch, lib) if p[0] == "bar"] == list(reversed(range(8)))
    patch.fixtures[1].aim_pan = 90
    turned = [p for p in stage_pixels(patch, lib) if p[0] == "bar"]
    assert all(math.isclose(p[2], 5) for p in turned)
    assert max(p[3] for p in turned) > 4.8 > min(p[3] for p in turned)


def test_pixels_respect_master_channel_and_guarded_dark_state():
    mode = catalog_bar().mode("34ch")
    pixels = (((1, 0, 0), 1.0), ((0, 1, 0), 0.25))
    state = LightState(0.5, pixels=pixels)
    data = render_mode(mode, state)
    a, b = mode.pixels[:2]
    assert data[a.slots["red"]] > data[b.slots["red"]]
    assert 0 < data[b.slots["green"]] < data[a.slots["red"]]
    state.intensity = 0
    assert all(render_mode(mode, state)[p.slots[role]] == 0 for p in mode.pixels for role in ("red", "green", "blue"))


def pixel_context(beat=2, energy=0.4):
    return Ctx(5, [0, 0.25, 0.5, 0.75, 1], [], MusicState(beat=beat, energy=energy), [(1, 0, 0), (0, 0, 1)], 234)


@pytest.mark.parametrize("name", ["pixel_wave", "pixel_chase", "pixel_vu", "pixel_sparkle",
                                 "pixel_rainbow", "pixel_split", "pixel_fill"])
def test_each_pixel_effect_returns_spatially_varied_safe_values(name):
    first = Layer(name).run(pixel_context())
    assert len(first) == 5 and len(set(first)) > 1
    assert first == Layer(name).run(pixel_context())
    assert all(0 <= value <= 1 for color, level in first for value in (*color, level))


def test_pixel_wave_direction_and_audio_progression():
    cx = pixel_context()
    left = Layer("pixel_wave").run(cx)
    assert Layer("pixel_wave", {"direction": "right_to_left"}).run(cx) == list(reversed(left))
    center = Layer("pixel_wave", {"direction": "center_out"}).run(cx)
    assert center[0] == center[-1]
    assert sum(g for _, g in Layer("pixel_vu").run(pixel_context(energy=0.8))) > sum(
        g for _, g in Layer("pixel_vu").run(cx))
    assert sum(g for _, g in Layer("pixel_fill", {"progress": 0.9}).run(cx)) > sum(
        g for _, g in Layer("pixel_fill", {"progress": 0.2}).run(cx))


def test_engine_pixel_output_flashes_uniformly_and_kill_zeros_every_slot():
    lib = ProfileLibrary()
    lib.profiles["mega"] = catalog_bar()
    patch = Patch([PatchedFixture("bar", "Bar", "mega", "34ch")])
    out = FakeOutput()
    show = Show(patch, lib, [out])
    music = SimMusic()
    music.start()
    engine = LiveEngine({"sim": music})
    show.set_source(engine)
    show.tick()
    assert len(show.states["bar"].pixels) == 8
    engine.settings.flash = True
    show.tick()
    assert not show.states["bar"].pixels
    show.killed = True
    assert out.last == {1: bytes(512)}
