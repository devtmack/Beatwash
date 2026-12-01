# SPDX-License-Identifier: GPL-3.0-or-later
"""Every Chauvet DJ GigBAR: PARs, derbies, strobe panels, spot heads and a laser on one bar.

Beatwash drives the lights like any fixture, holds a built-in laser off whatever the look,
lights a strobe panel only with white in the look and never through its built-in strobe
programs, shows each derby's nearest colour preset and turns it slowly while lit, and holds
a laser bar dark in an auto-show mode, where it could start its own laser."""

import re

import pytest

from beatwash.catalog import Catalog, profile_key
from beatwash.fixtures import LASER_KEY, parse_profile
from beatwash.render import DERBY_KEY, LASER_ON, STROBE_GATE, STROBE_PATTERN_KEY, LightState, render_mode

RED = LightState(intensity=1.0, color=(1.0, 0.0, 0.0))
RED_HALF = LightState(intensity=0.5, color=(1.0, 0.0, 0.0))
WHITE_HALF = LightState(intensity=0.5, color=(1.0, 1.0, 1.0))
DARK = LightState(intensity=0.0, color=(1.0, 0.0, 0.0))
STROBE = LightState(intensity=1.0, color=(1.0, 1.0, 1.0), uv=1.0, strobe_hz=10)

# Every model, past and current: catalog id -> (full mode, has a built-in laser).
MODELS = {
    "beatwash:chauvet-dj/gigbar": ("20ch", True),
    "beatwash:chauvet-dj/gigbar-irc": ("20ch", True),
    "ofl:chauvet-dj/gigbar-2": ("23ch", True),
    "beatwash:chauvet-dj/gigbar-lt": ("17ch", False),
    "beatwash:chauvet-dj/gigbar-flex": ("20ch", False),
    "beatwash:chauvet-dj/gigbar-move": ("35ch", True),
    "beatwash:chauvet-dj/gigbar-move-ils": ("51ch", True),
    "beatwash:chauvet-dj/gigbar-move-plus-ils": ("51ch", True),
    "beatwash:chauvet-dj/gigbar-3-ils": ("132ch", False),
    "beatwash:chauvet-dj/gigbar-bridge-ils": ("46ch", False),
    "beatwash:chauvet-dj/gigbar-bridge-beam-ils": ("60ch", False),
}
# Modes that only run the bar's own auto or sound shows: nothing for Beatwash to drive.
AUTO_ONLY = {"3ch", "2ch"}


@pytest.fixture(scope="module")
def cat():
    c = Catalog()
    assert c.available
    return c


def prof(cat, cid):
    return parse_profile(profile_key(cid), cat.profile(cid))


def values(mode, state):
    return dict(zip([c.key for c in mode.channels], render_mode(mode, state)))


def driven_modes():
    return [(cid, m) for cid in MODELS for m in _mode_names(cid) if m not in AUTO_ONLY]


def _mode_names(cid):
    c = Catalog()
    return [m.name for m in parse_profile(profile_key(cid), c.profile(cid)).modes]


def test_every_gigbar_is_in_the_catalog(cat):
    found = {r["id"] for r in cat.search("gigbar", limit=100)["results"]}
    assert set(MODELS) <= found
    # Library entries with wrong channel maps are replaced by Beatwash's own profiles.
    for old in ("qlc:Chauvet/Chauvet-GigBAR-Flex", "qlc:Chauvet/Chauvet-GigBar-IRC", "qlc:Chauvet/Chauvet-GigBAR-Move"):
        assert old not in found
    assert cat.info()["counts"]["beatwash"] >= 10


@pytest.mark.parametrize("cid", sorted(MODELS))
def test_gigbar_is_a_bar_not_a_hazard(cat, cid):
    p = prof(cat, cid)
    full, laser = MODELS[cid]
    assert p.hazard == "" and p.kind == "bar" and p.laser_part is laser
    assert full in [m.name for m in p.modes] and p.mode(full).footprint == int(full[:-2])
    if laser:
        assert p.part_mode_safe(p.mode(full)) and not p.part_mode_safe(p.mode("3ch"))


@pytest.mark.parametrize("cid,mode", driven_modes())
def test_every_mode_lights_its_parts_and_never_its_laser(cat, cid, mode):
    m = prof(cat, cid).mode(mode)
    lit = values(m, RED)
    reds = [k for k in lit if re.search(r"red", k, re.I) and not LASER_KEY.search(k)]
    assert any(lit[k] > 0 for k in reds), "the PARs should light red"
    for state in (RED, WHITE_HALF, STROBE, DARK):
        v = values(m, state)
        for ch in m.channels:
            if LASER_KEY.search(ch.key):
                off = next((r for r in ch.ranges if r.kind == "NoFunction" or
                            re.search(r"off|blackout|stop", f"{r.detail} {r.comment}", re.I)), None)
                assert v[ch.key] == (off.lo if off else 0), ch.key
            if STROBE_PATTERN_KEY.search(ch.key):
                at = next(r for r in ch.ranges if r.lo <= v[ch.key] <= r.hi)
                assert not re.search(r"program|auto", f"{at.detail} {at.comment}", re.I), "no built-in strobe show"
    dark = values(m, DARK)
    for ch in m.channels:
        if ch.role in ("red", "green", "blue", "white", "amber", "uv") and not LASER_KEY.search(ch.key):
            assert dark[ch.key] == 0, ch.key


@pytest.mark.parametrize("cid", sorted(MODELS))
def test_pars_follow_the_level(cat, cid):
    """A spot head's or strobe LED's dimmer is not a master: the PARs still dim themselves."""
    m = prof(cat, cid).mode(MODELS[cid][0])

    def par_output(state):
        v = values(m, state)
        dims = [ch for ch in m.channels if re.match(r"par", ch.key, re.I) and ch.role == "intensity"]
        if dims:
            return sum(v[c.key] for c in dims)
        return sum(v[c.key] for c in m.channels if re.match(r"par", c.key, re.I) and c.role == "red")

    assert 0 < par_output(RED_HALF) < par_output(RED)


def test_derby_colour_macro_follows_the_look(cat):
    m = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("23ch")
    assert 25 <= values(m, RED)["Derby 1 Color"] <= 49                     # red
    assert 175 <= values(m, WHITE_HALF)["Derby 1 Color"] <= 199            # red + green + blue
    teal = LightState(intensity=1.0, color=(0.0, 1.0, 1.0))
    assert 150 <= values(m, teal)["Derby 2 Color"] <= 174                  # green + blue
    assert values(m, DARK)["Derby 1 Color"] <= 24                          # blackout
    dim = LightState(intensity=0.05, color=(1.0, 0.0, 0.0))
    assert values(m, dim)["Derby 1 Color"] <= 24, "a derby has no dimmer: too dim to show is off"


@pytest.mark.parametrize("cid", sorted(MODELS))
def test_derbies_turn_slowly_while_lit(cat, cid):
    m = prof(cat, cid).mode(MODELS[cid][0])
    motors = [ch for ch in m.channels if DERBY_KEY.search(ch.key) and re.search(r"rotat", ch.key, re.I)]
    if not motors:
        pytest.skip("no derbies")
    for ch in motors:
        on, off = values(m, RED)[ch.key], values(m, DARK)[ch.key]
        turning = next(r for r in ch.ranges if r.lo <= on <= r.hi)
        assert turning.size > 20 and on < turning.lo + 0.5 * (turning.hi - turning.lo), "a slow turn"
        stopped = next(r for r in ch.ranges if r.lo <= off <= r.hi)
        assert stopped.size <= 6 or re.search(r"stop|hold", f"{stopped.detail} {stopped.comment} {stopped.start}", re.I)


def test_strobe_panel_lights_only_with_white_and_never_runs_its_programs(cat):
    g2 = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("23ch")
    # GigBAR 2: 000-009 on the pattern channel is an auto strobe program, so there is no
    # steady panel; it lights only while the look strobes, through the manual strobe range.
    assert values(g2, RED)["White Strobe Dimmer"] == 0
    assert values(g2, WHITE_HALF)["White Strobe Dimmer"] == 0
    v = values(g2, STROBE)
    assert 190 <= v["Strobe Patterns"] <= 209 and v["White Strobe Dimmer"] == 255
    # GigBAR LT: 000-009 is "all on", so the panel follows the white in the look.
    lt = prof(cat, "beatwash:chauvet-dj/gigbar-lt").mode("17ch")
    assert values(lt, RED)["Strobe Dimmer"] == 0 and values(lt, WHITE_HALF)["Strobe Dimmer"] == 128
    assert values(lt, WHITE_HALF)["Strobe Pattern"] <= 9
    # Move ILS: plain strobe LED dimmers.
    mv = prof(cat, "beatwash:chauvet-dj/gigbar-move-ils").mode("51ch")
    assert values(mv, RED)["Strobe LED 1 Dimmer"] == 0 and values(mv, WHITE_HALF)["Strobe LED 4 Dimmer"] == 128


@pytest.mark.parametrize("cid,mode,key", [
    ("ofl:chauvet-dj/gigbar-2", "11ch", "White Strobe"),
    ("beatwash:chauvet-dj/gigbar-irc", "9ch", "White Strobe Dimmer / Speed"),
    ("beatwash:chauvet-dj/gigbar-flex", "8ch", "White Strobe Dimmer / Speed"),
    ("beatwash:chauvet-dj/gigbar-move", "17ch", "White Strobe Dimmer / Speed"),
    ("beatwash:chauvet-dj/gigbar-lt", "6ch", "Strobe Dimmer / Speed"),
])
def test_a_bright_white_never_spills_into_the_strobe_range(cat, cid, mode, key):
    """"000-054 dimmer, 055-255 strobe": full white is the top of the dimmer, not a strobe."""
    m = prof(cat, cid).mode(mode)
    assert 0 < values(m, LightState(intensity=1.0, color=(1, 1, 1)))[key] <= 54
    assert values(m, STROBE)[key] >= 55


@pytest.mark.parametrize("cid,mode,wheel", [
    ("beatwash:chauvet-dj/gigbar-move-ils", "51ch", "Spot 1 Color Wheel"),
    ("beatwash:chauvet-dj/gigbar-move-plus-ils", "30ch", "Spots Color Wheel"),
    ("beatwash:chauvet-dj/gigbar-bridge-ils", "46ch", "Spot 2 Color Wheel"),
])
def test_spot_heads_follow_the_look_on_their_colour_wheel(cat, cid, mode, wheel):
    m = prof(cat, cid).mode(mode)
    assert 7 <= values(m, RED)[wheel] <= 13                        # red slot
    assert values(m, WHITE_HALF)[wheel] <= 6                       # white
    dimmer = wheel.replace("Color Wheel", "Dimmer")
    assert values(m, RED)[dimmer] == 255 and values(m, RED_HALF)[dimmer] == 128


def test_beam_heads_and_rings_mix_colour(cat):
    m = prof(cat, "beatwash:chauvet-dj/gigbar-bridge-beam-ils").mode("60ch")
    v = values(m, RED)
    assert v["Beam 1 Red"] == 255 and v["Beam 1 Dimmer"] == 255 and v["Ring 2 Red"] == 255
    assert v["Ring Programs"] <= 31                                 # no built-in ring program


def test_strip_pixels_on_gigbar_3(cat):
    m = prof(cat, "beatwash:chauvet-dj/gigbar-3-ils").mode("132ch")
    assert len(m.pixels) == 2 + 2 + 37
    assert values(m, RED)["Strip 37 Red"] == 255


def test_auto_show_mode_is_held_dark(cat):
    from beatwash.fixtures import ProfileLibrary
    from beatwash.outputs.fake import FakeOutput
    from beatwash.patch import Patch
    from beatwash.show import Show, Source

    class Bright(Source):
        def states(self, show, now):
            return {f.id: LightState(intensity=1.0, color=(1, 1, 1)) for f in show.patch.fixtures}

    for cid in (c for c, (_, laser) in MODELS.items() if laser):
        p = prof(cat, cid)
        lib = ProfileLibrary()
        lib.profiles[p.key] = p
        for mode, lit in (("3ch", False), (MODELS[cid][0], True)):
            patch = Patch.from_dict({"fixtures": [{"id": "gb", "name": "GigBAR", "profile": p.key, "mode": mode,
                                                   "universe": 1, "address": 1}]})
            show = Show(patch, lib, [FakeOutput()])
            show.set_source(Bright())
            frames = show.compute(0.0)
            assert any(frames[1][:p.mode(mode).footprint]) is lit, (cid, mode)


# ---------------------------------------------------------------- armed lasers (Tyler, Dec 1)
def _laser_channels(m):
    return [ch for ch in m.channels if LASER_KEY.search(ch.key)]


@pytest.mark.parametrize("cid", sorted(c for c, (_, laser) in MODELS.items() if laser))
def test_armed_laser_shows_a_steady_colour_and_never_strobes(cat, cid):
    p = prof(cat, cid)
    for m in p.modes:
        if not p.part_mode_safe(m):
            continue
        on = LightState(intensity=1.0, color=(1.0, 0.0, 0.0), extra={LASER_ON: 1.0})
        v_on, v_off = values(m, on), values(m, RED)
        if m.name in ("52ch", "30ch"):         # its laser strobe has no "no strobe" range: stays off
            assert v_on == v_off
            continue
        colour = [ch for ch in _laser_channels(m) if not re.search(r"strobe|pattern|movement|rotat", ch.key, re.I)]
        assert colour, m.name
        assert any(v_on[c.key] != v_off[c.key] for c in colour), (cid, m.name, "laser should light")
        for ch in _laser_channels(m):
            at = next((r for r in ch.ranges if r.lo <= v_on[ch.key] <= r.hi), None)
            text = f"{at.detail} {at.comment}" if at else ""
            assert not re.search(r"strobe|sound|auto|alternate", text, re.I) or \
                re.search(r"no strobe", text, re.I), (ch.key, text)


def test_laser_runs_only_when_armed_in_a_drop_with_the_master_up(cat):
    from beatwash.fixtures import ProfileLibrary
    from beatwash.outputs.fake import FakeOutput
    from beatwash.patch import Patch
    from beatwash.show import Show, Source

    class Drop(Source):
        laser = 1.0

        def states(self, show, now):
            return {f.id: LightState(intensity=1.0, color=(0, 1, 0), extra={"laser": self.laser})
                    for f in show.patch.fixtures}

    p = prof(cat, "beatwash:chauvet-dj/gigbar-move-plus-ils")
    lib = ProfileLibrary()
    lib.profiles[p.key] = p
    patch = Patch.from_dict({"fixtures": [{"id": "gb", "name": "GigBAR", "profile": p.key, "mode": "51ch",
                                           "universe": 1, "address": 1}]})
    show = Show(patch, lib, [FakeOutput()])
    src = Drop()
    show.set_source(src)
    laser = 31                                   # "Laser Control", channel 32
    assert 74 <= show.compute(0.0)[1][laser] <= 107          # green, steady
    src.laser = 0.0
    assert show.compute(0.1)[1][laser] == 0                   # not asked: blackout
    src.laser = 1.0
    show.master = 0.01
    assert show.compute(0.2)[1][laser] == 0                   # master down: off
    show.master = 1.0
    show.killed = True
    assert not any(show.compute(0.3)[1])                      # Kill wins over everything


def test_engine_strobe_flashes_strobe_panels_with_no_steady_mode(cat):
    m = prof(cat, "ofl:chauvet-dj/gigbar-2").mode("23ch")
    on = values(m, LightState(intensity=1.0, color=(1, 1, 1), extra={STROBE_GATE: 1.0}))
    off = values(m, LightState(intensity=0.0, color=(1, 1, 1), extra={STROBE_GATE: 1.0}))
    assert 190 <= on["Strobe Patterns"] <= 209 and on["White Strobe Dimmer"] == 255
    assert on["White / UV Strobe Speed"] == 0                 # its own speed at the slowest
    assert off["White Strobe Dimmer"] == 0                    # gated by the engine's flashes


def test_engine_strobe_sets_the_gate():
    from beatwash.engine.core import LiveEngine
    import inspect
    assert "STROBE_GATE" in inspect.getsource(LiveEngine.states)


# ---------------------------------------------------------------- Tyler's GigBAR Move+ ILS, part by part
MOVE_PLUS = "beatwash:chauvet-dj/gigbar-move-plus-ils"


@pytest.mark.parametrize("mode", ["51ch", "29ch", "52ch", "30ch", "50ch", "28ch"])
def test_move_plus_ils_every_part(cat, mode):
    m = prof(cat, MOVE_PLUS).mode(mode)
    assert m.footprint == int(mode[:-2])
    single = mode in ("29ch", "30ch", "28ch")
    par, derby = ("Pars", "Derbies") if single else ("Par 2", "Derby 1")
    spot = "Spots" if single else "Spot 2"
    # PARs and derbies: colour mixing, UV accent
    v = values(m, LightState(intensity=1.0, color=(0.0, 0.0, 1.0), uv=0.6))
    assert v[f"{par} Blue"] == 255 and v[f"{par} Red"] == 0 and v[f"{par} UV"] == 153
    assert v[f"{derby} Blue"] == 255 and 1 <= v[f"{derby} Rotation"] <= 127
    # strobe LEDs: only with white; their strobe channel steady unless asked
    assert all(v[f"Strobe LED {i} Dimmer"] == 0 for i in (1, 2, 3, 4))
    w = values(m, LightState(intensity=1.0, color=(1, 1, 1)))
    assert all(w[f"Strobe LED {i} Dimmer"] == 255 for i in (1, 2, 3, 4)) and w["Strobe LEDs Strobe"] <= 11
    # spot heads: position, colour wheel, dimmer, open shutter
    v = values(m, LightState(intensity=0.5, color=(0, 1, 0), pan=0.25, tilt=0.75))
    assert v[f"{spot} Pan"] == 64 and v[f"{spot} Tilt"] == 191
    assert 28 <= v[f"{spot} Color Wheel"] <= 34 and v[f"{spot} Dimmer"] == 128 and 4 <= v[f"{spot} Shutter"] <= 7
    assert v[f"{spot} Gobo Wheel"] <= 5
    # laser: off unless armed
    for ch in _laser_channels(m):
        assert v[ch.key] == 0, ch.key
