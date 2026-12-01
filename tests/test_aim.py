"""Moving heads that point at things (beatwash.aim): the pan and tilt maths on known
layouts, a round trip through the Stage view's own rotations, 16-bit pan and tilt, saved
positions in the show and venue files, effects that point the heads, and the laser rule."""

import json
import math
import random

import pytest
from fastapi.testclient import TestClient

from beatwash.aim import (BUILT_IN, aim_point, clean_positions, pan_tilt, pivot, resolve_aim,
                          sweep_point, target_point)
from beatwash.catalog import ofl as ofl_conv
from beatwash.engine.core import LiveEngine
from beatwash.engine.music import SimMusic
from beatwash.engine.user_effects import clean_effect
from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.outputs import FakeOutput
from beatwash.patch import DEFAULT_STAGE, Patch, PatchedFixture
from beatwash.render import LightState, render_mode
from beatwash.server import create_app
from beatwash.show import Show

STAGE = dict(DEFAULT_STAGE)
SHAPE = {"pan_max": 540, "tilt_max": 270}


def head(**kw):
    return PatchedFixture(**{"id": "m1", "name": "Spot 1", "profile": "spot", "mode": "8ch", **kw})


def close(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ---------------------------------------------------------------------------- known layouts
def test_a_hung_head_points_straight_down_at_the_spot_under_it():
    f = head(x=0.3)                          # on the truss, the default for a moving head
    (X, _, Z), hung = pivot(f, STAGE)
    assert hung
    under = (X, 0.0, Z)
    assert close(pan_tilt(f, SHAPE, STAGE, under), (0.5, 0.5))


def test_a_standing_head_points_straight_up_and_level_into_the_room():
    f = head(mount="floor", x=0.5, y=0.0)
    (X, Y, Z), hung = pivot(f, STAGE)
    assert not hung and Y > 0
    assert close(pan_tilt(f, SHAPE, STAGE, (X, Y + 5, Z)), (0.5, 0.5))
    # Level toward the crowd: the head tilts a quarter turn (90 of 270 degrees).
    assert close(pan_tilt(f, SHAPE, STAGE, (X, Y, Z + 4)), (0.5, 0.5 + 90 / 270))
    # Level to stage right: pan a quarter turn too (90 of 540 degrees).
    assert close(pan_tilt(f, SHAPE, STAGE, (X + 4, Y, Z)), (0.5 + 90 / 540, 0.5 + 90 / 270))


def test_a_hung_head_level_into_the_room_and_the_turned_body():
    f = head(x=0.5)
    (X, Y, Z), _ = pivot(f, STAGE)
    assert close(pan_tilt(f, SHAPE, STAGE, (X, Y, Z + 4)), (0.5, 0.5 + 90 / 270))
    # A body hung turned half way round needs the yoke turned half way back.
    turned = head(x=0.5, aim_pan=180)
    pan, tilt = pan_tilt(turned, SHAPE, STAGE, (X, Y, Z + 4))
    assert math.isclose(abs(pan - 0.5), 180 / 540, abs_tol=1e-6) or math.isclose(tilt, 0.5 - 90 / 270, abs_tol=1e-6)


def test_the_nearest_way_round_wins():
    """A 540 degree head reaches some places two ways: it takes the one nearest to where it is."""
    f = head(mount="floor", x=0.5, y=0.0)
    (X, Y, Z), _ = pivot(f, STAGE)
    right = (X + 4, Y, Z)
    a = pan_tilt(f, SHAPE, STAGE, right, near=(0.5, 0.8))
    b = pan_tilt(f, SHAPE, STAGE, right, near=(0.0, 0.8))
    assert close(a, (0.5 + 90 / 540, 0.5 + 90 / 270))
    assert close(b, (0.5 - 270 / 540, 0.5 + 90 / 270))        # 270 left lands in the same place


def test_out_of_reach_clamps_to_the_nearest_it_can():
    f = head(mount="floor", x=0.5, y=0.0)
    small = {"pan_max": 90, "tilt_max": 60}
    (X, Y, Z), _ = pivot(f, STAGE, small)
    pan, tilt = pan_tilt(f, small, STAGE, (X - 4, Y, Z))      # level and hard left
    assert 0.0 <= pan <= 1.0 and 0.0 <= tilt <= 1.0


# ---------------------------------------------------------------------------- round trip
def rot_x(a, v):
    x, y, z = v
    return (x, y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a))


def rot_y(a, v):
    x, y, z = v
    return (x * math.cos(a) + z * math.sin(a), y, -x * math.sin(a) + z * math.cos(a))


def rot_z(a, v):
    x, y, z = v
    return (x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a), z)


def beam(f, shape, pan, tilt):
    """Where web/stage3d.js points the beam: root turned by -aim_pan, flipped when hung,
    the yoke turned by pan and the head by tilt, the light along the head's +y."""
    d = (0.0, 1.0, 0.0)
    d = rot_x((tilt - 0.5) * math.radians(shape["tilt_max"]), d)
    d = rot_y((pan - 0.5) * math.radians(shape["pan_max"]), d)
    if (f.mount or "truss") == "truss":
        d = rot_z(math.pi, d)
    return rot_y(-math.radians(f.aim_pan), d)


@pytest.mark.parametrize("seed", range(8))
def test_the_beam_lands_on_the_target_the_way_the_stage_view_draws_it(seed):
    rnd = random.Random(seed)
    stage = {"width": rnd.uniform(4, 14), "depth": rnd.uniform(3, 9), "truss_height": rnd.uniform(2.5, 6),
             "truss_y": rnd.uniform(0, 1)}
    for _ in range(20):
        f = head(x=rnd.uniform(0, 1), y=rnd.uniform(0, 1), mount=rnd.choice(["", "truss", "stand", "floor"]),
                 z=rnd.uniform(1, 3), aim_pan=rnd.uniform(0, 360))
        target = (rnd.uniform(-6, 6), rnd.uniform(0, 4), rnd.uniform(-4, 8))
        pan, tilt = pan_tilt(f, SHAPE, stage, target)
        (px, py, pz), _ = pivot(f, stage, SHAPE)
        v = (target[0] - px, target[1] - py, target[2] - pz)
        n = math.sqrt(sum(c * c for c in v))
        want = tuple(c / n for c in v)
        assert close(beam(f, SHAPE, pan, tilt), want, 1e-6), (f, target)


# ---------------------------------------------------------------------------- 16-bit output
def mover_profile(laser=False):
    channels = {
        "Pan": {"fineChannelAliases": ["Pan fine"], "capability": {"type": "Pan", "angleStart": "0deg", "angleEnd": "540deg"}},
        "Tilt": {"fineChannelAliases": ["Tilt fine"], "capability": {"type": "Tilt", "angleStart": "0deg", "angleEnd": "270deg"}},
        "Dimmer": {"capability": {"type": "Intensity"}},
        "Red": {"capability": {"type": "ColorIntensity", "color": "Red"}},
        "Green": {"capability": {"type": "ColorIntensity", "color": "Green"}},
        "Blue": {"capability": {"type": "ColorIntensity", "color": "Blue"}},
    }
    names = ["Pan", "Pan fine", "Tilt", "Tilt fine", "Dimmer", "Red", "Green", "Blue"]
    if laser:
        channels["Laser"] = {"capability": {"type": "Generic"}}
        names.append("Laser")
    prof = {"name": "Laser Spot" if laser else "Spot", "categories": ["Moving Head"],
            "physical": {"focus": {"panMax": 540, "tiltMax": 270}},
            "availableChannels": channels, "modes": [{"name": "8ch", "channels": names}]}
    return parse_profile("laser-spot" if laser else "spot", ofl_conv.normalize(prof, "Test"))


def test_pan_and_tilt_go_out_16_bit():
    p = mover_profile()
    assert p.kind == "moving_head" and p.shape()["pan_max"] == 540
    m = p.mode("8ch")
    assert [c.role for c in m.channels][:4] == ["pan", "pan_fine", "tilt", "tilt_fine"]
    f = head()
    pan, tilt = pan_tilt(f, p.shape(), STAGE, target_point("dj", f, STAGE))
    out = render_mode(m, LightState(1.0, (1, 1, 1), pan=pan, tilt=tilt))
    assert (out[0] << 8 | out[1]) == round(pan * 65535)
    assert (out[2] << 8 | out[3]) == round(tilt * 65535)
    assert out[1] or out[3], "the fine channels carry the part a coarse step can't"


# ---------------------------------------------------------------------------- positions
def test_positions_are_cleaned_and_built_ins_cant_be_overwritten():
    got = clean_positions([
        {"name": "  Floor   sweep ", "a": [0.2, -0.3, 0], "b": [0.8, -0.3]},
        {"name": "DJ", "a": [0.5, 0.5, 1]},             # a built-in's name
        {"name": "Bad", "a": "the bar"},
        {"name": "Ok", "a": "crowd"},
        "nope",
    ])
    assert got == [{"name": "Floor sweep", "a": [0.2, -0.3, 0.0], "b": [0.8, -0.3, 0.0]},
                   {"name": "Ok", "a": "crowd"}]
    assert resolve_aim("DJ", got) == {"a": "dj"}
    assert resolve_aim("Floor sweep", got)["b"] == [0.8, -0.3, 0.0]
    assert resolve_aim("Gone", got) is None and resolve_aim("", got) is None
    assert set(BUILT_IN.values()) == {"dj", "floor", "crowd", "ceiling"}


def test_a_sweep_eases_between_its_two_spots():
    a, b = (0.0, 0.0, 0.0), (4.0, 0.0, 2.0)
    assert sweep_point(a, b, 0) == a
    assert close(sweep_point(a, b, 32), b)
    assert close(sweep_point(a, b, 64), a)
    f = head()
    aim = {"a": [0.0, -0.3, 0.0], "b": [1.0, -0.3, 0.0]}
    xs = [aim_point(aim, f, STAGE, beat)[0] for beat in range(0, 33, 4)]
    assert xs == sorted(xs) and xs[0] < 0 < xs[-1]


def test_positions_and_point_at_ride_in_the_show_file(tmp_path):
    lib = ProfileLibrary()
    lib.profiles["spot"] = mover_profile()
    patch = Patch([head(point_at="Floor sweep")], "Gig", positions=[{"name": "Floor sweep", "a": "floor", "b": [0.9, -0.2, 0]}])
    show = Show(patch, lib, [FakeOutput()], show_path=tmp_path / "show.json")
    c = TestClient(create_app(show, tmp_path / "profiles"))
    st = c.get("/api/state").json()
    assert st["show"]["positions"][0]["name"] == "Floor sweep"
    assert st["show"]["fixtures"][0]["point_at"] == "Floor sweep"
    # The Stage view and the Patch table save without the positions: they stay.
    r = c.put("/api/patch", json={"name": "Gig", "fixtures": st["show"]["fixtures"]}).json()
    assert r["ok"] and r["show"]["positions"] == st["show"]["positions"]
    saved = json.loads((tmp_path / "show.json").read_text())
    assert saved["positions"] == st["show"]["positions"]
    again = Patch.from_dict(saved)
    assert again.positions == patch.positions and again.fixtures[0].point_at == "Floor sweep"
    # A clicked spot is stored as the spot itself.
    fx = dict(st["show"]["fixtures"][0], point_at={"a": [0.25, -0.5], "b": None})
    r = c.put("/api/patch", json={"name": "Gig", "fixtures": [fx]}).json()
    assert r["show"]["fixtures"][0]["point_at"] == {"a": [0.25, -0.5, 0.0]}


def test_venues_carry_the_positions(tmp_path):
    from beatwash.venues import VenueStore
    patch = Patch([head(point_at="Ok")], "Gig", positions=[{"name": "Ok", "a": "crowd"}])
    show = Show(patch, ProfileLibrary(), [FakeOutput()])
    data = VenueStore(tmp_path, show).capture("Club")
    assert data["patch"]["positions"] == [{"name": "Ok", "a": "crowd"}]
    assert Patch.from_dict(data["patch"]).fixtures[0].point_at == "Ok"


def test_effects_keep_their_movers_position():
    eff = clean_effect({"name": "Drop on DJ", "layers": [{"base": "pulse"}], "movers": " DJ "})
    assert eff["movers"] == "DJ"
    assert "movers" not in clean_effect({"name": "Plain", "layers": [{"base": "pulse"}]})


# ---------------------------------------------------------------------------- engine
def engine_show(fixtures, positions=None, laser=False):
    lib = ProfileLibrary()
    lib.profiles["spot"] = mover_profile()
    lib.profiles["laser-spot"] = mover_profile(laser=True)
    show = Show(Patch(fixtures, "Gig", positions=positions), lib, [FakeOutput()])
    eng = LiveEngine({"sim": SimMusic(bpm=120, t0=0.0)}, seed=4)
    show.set_source(eng)
    return show, eng


def settle(show, t0=10.0):
    for k in range(40):              # the heads glide; let them arrive
        show.compute(now=t0 + k * 0.05)
    return show.states


def test_a_pointed_head_holds_its_target_and_the_others_follow_the_music():
    f = head(id="m1", point_at="DJ")
    g = head(id="m2", name="Spot 2", x=0.8)
    show, _ = engine_show([f, g])
    st = settle(show)
    want = pan_tilt(f, mover_profile().shape(), show.patch.stage, target_point("dj", f, show.patch.stage))
    assert close((st["m1"].pan, st["m1"].tilt), want, 0.02)
    later = settle(show, 30.0)
    assert close((later["m1"].pan, later["m1"].tilt), want, 0.02)
    assert (later["m2"].pan, later["m2"].tilt) != (st["m2"].pan, st["m2"].tilt)    # still dancing


def test_an_effect_points_every_free_head():
    f, g = head(id="m1"), head(id="m2", name="Spot 2", x=0.9, point_at="Ceiling")
    show, eng = engine_show([f, g])
    settle(show)
    eng.scene.movers = "DJ"           # the effect running now says: all heads on the DJ
    st = settle(show, 12.0)
    stage = show.patch.stage
    shape = mover_profile().shape()
    assert close((st["m1"].pan, st["m1"].tilt), pan_tilt(f, shape, stage, target_point("dj", f, stage)), 0.02)
    # A head pointed on the Stage view keeps its own target.
    assert close((st["m2"].pan, st["m2"].tilt), pan_tilt(g, shape, stage, target_point("ceiling", g, stage)), 0.02)


def test_kill_still_blacks_out_a_pointed_head():
    show, _ = engine_show([head(point_at="DJ")])
    settle(show)
    show.killed = True
    frames = show.compute(now=20.0)
    assert all(not any(b) for b in frames.values())


def test_a_head_with_a_laser_never_aims_into_the_crowd_unless_lasers_are_armed():
    assert mover_profile(laser=True).kind == "moving_head"
    f = head(id="l1", profile="laser-spot", point_at="Dance floor")
    show, eng = engine_show([f])
    stage = show.patch.stage
    into_crowd = pan_tilt(f, mover_profile().shape(), stage, target_point("floor", f, stage))
    st = settle(show)
    assert not close((st["l1"].pan, st["l1"].tilt), into_crowd, 0.05)
    assert st["l1"].tilt >= 0.35 - 1e-9          # it follows the music instead, above the floor line
    # On the stage itself is fine.
    show.patch.fixtures[0].point_at = "DJ"
    st = settle(show, 20.0)
    assert close((st["l1"].pan, st["l1"].tilt), pan_tilt(f, mover_profile().shape(), stage, target_point("dj", f, stage)), 0.02)
    # Armed, it may.
    show.patch.fixtures[0].point_at = "Dance floor"
    eng.settings.laser = True
    st = settle(show, 30.0)
    assert close((st["l1"].pan, st["l1"].tilt), into_crowd, 0.02)


def test_the_editor_preview_points_the_heads_too():
    from beatwash.engine.user_effects import compile_layers
    f = head()
    show, eng = engine_show([f])
    settle(show)
    eff = clean_effect({"name": "On the DJ", "layers": [{"base": "pulse"}], "movers": "DJ"})
    eng.set_preview(compile_layers(eff), 12.0, eff["name"], eff["movers"])
    st = settle(show, 12.0)
    stage = show.patch.stage
    assert close((st["m1"].pan, st["m1"].tilt), pan_tilt(f, mover_profile().shape(), stage, target_point("dj", f, stage)), 0.02)
