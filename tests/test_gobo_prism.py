"""Gobo wheel, gobo rotation, prism and focus on spots: roles read from the profiles,
rendered into the wheel's own slots and ranges, open and without prism unless a look or
an effect asks, and the engine's built-in looks (a new gobo each phrase, the prism in
drops, a slow spin in breakdowns)."""

import pytest

from beatwash.catalog import ofl as ofl_conv
from beatwash.engine.core import GOBO_COUNT, PHRASE_BEATS, LiveEngine, beam_look
from beatwash.engine.music import MusicSource, MusicState, Phrase, place_in_phrases
from beatwash.engine.user_effects import clean_effect
from beatwash.fixtures import ProfileLibrary, parse_profile
from beatwash.render import LightState, render_mode

from test_engine_features import make_show

SPOT = {"name": "Spot", "categories": ["Moving Head"], "availableChannels": {
    "Dimmer": {"capability": {"type": "Intensity"}},
    "Gobo": {"capabilities": [
        {"dmxRange": [0, 9], "type": "WheelSlot", "slotNumber": 1},
        {"dmxRange": [10, 19], "type": "WheelSlot", "slotNumber": 2},
        {"dmxRange": [20, 29], "type": "WheelSlot", "slotNumber": 3},
        {"dmxRange": [30, 39], "type": "WheelSlot", "slotNumber": 4},
        {"dmxRange": [40, 255], "type": "WheelShake", "slotNumberStart": 2, "slotNumberEnd": 4}]},
    "Gobo Rotation": {"capabilities": [
        {"dmxRange": [0, 9], "type": "WheelSlotRotation", "speed": "stop"},
        {"dmxRange": [10, 127], "type": "WheelSlotRotation", "speedStart": "fast CW", "speedEnd": "slow CW"},
        {"dmxRange": [128, 255], "type": "WheelSlotRotation", "speedStart": "slow CCW", "speedEnd": "fast CCW"}]},
    "Prism": {"capabilities": [
        {"dmxRange": [0, 127], "type": "NoFunction"},
        {"dmxRange": [128, 255], "type": "Prism", "comment": "3-facet"}]},
    "Prism Rotation": {"capabilities": [
        {"dmxRange": [0, 255], "type": "PrismRotation", "speedStart": "slow CW", "speedEnd": "fast CW"}]},
    "Focus": {"capability": {"type": "Focus", "distanceStart": "near", "distanceEnd": "far"}}},
    "wheels": {"Gobo": {"slots": [{"type": "Open"}, {"type": "Gobo", "name": "Star"},
                                  {"type": "Gobo", "name": "Dots"}, {"type": "Gobo", "name": "Ring"}]}},
    "modes": [{"name": "6ch", "channels": ["Dimmer", "Gobo", "Gobo Rotation", "Prism", "Prism Rotation", "Focus"]}]}


@pytest.fixture
def spot():
    return parse_profile("spot", ofl_conv.normalize(SPOT, "Test")).mode("6ch")


def test_roles_are_read_from_the_profile(spot):
    assert [c.role for c in spot.channels] == ["intensity", "gobo", "gobo_rotation", "prism", "generic", "focus"]


def test_nothing_asked_is_open_still_and_without_prism(spot):
    out = render_mode(spot, LightState(1.0, (1, 1, 1)))
    assert out[1] <= 9          # open slot
    assert out[2] <= 9          # gobo still
    assert out[3] <= 127        # prism out
    assert out[4] == 0          # prism rotation held at its default
    assert out[5] == spot.channels[5].default


def test_gobos_go_round_the_wheel_and_wrap(spot):
    slot = lambda k: render_mode(spot, LightState(1.0, (1, 1, 1), gobo=k))[1]  # noqa: E731
    assert 10 <= slot(1) <= 19 and 20 <= slot(2) <= 29 and 30 <= slot(3) <= 39
    assert slot(4) == slot(1), "a wheel with three gobos wraps round"
    assert all(slot(k) < 40 for k in range(1, GOBO_COUNT + 1)), "never a shake"


def test_spin_turns_clockwise_slow_to_fast(spot):
    spin = lambda k: render_mode(spot, LightState(1.0, (1, 1, 1), gobo=1, gobo_spin=k))[2]  # noqa: E731
    slow, fast = spin(0.15), spin(1.0)
    assert 10 <= fast < slow <= 127, "the range runs fast to slow, so faster is lower"
    assert spin(0.0) <= 9


def test_prism_and_focus(spot):
    on = render_mode(spot, LightState(1.0, (1, 1, 1), prism=True))
    assert 128 <= on[3] <= 255 and on[4] == 0
    assert render_mode(spot, LightState(1.0, (1, 1, 1), focus=1.0))[5] == 255
    assert render_mode(spot, LightState(1.0, (1, 1, 1), focus=0.0))[5] == 0


def test_dark_keeps_the_gobo_so_it_doesnt_flick(spot):
    out = render_mode(spot, LightState(0.0, (0, 0, 0), gobo=2, prism=True))
    assert out[0] == 0 and 20 <= out[1] <= 29 and out[3] >= 128


def test_fixtures_without_these_channels_are_unchanged():
    lib = ProfileLibrary()
    for key in ("shehds-par-7x18-rgbwauv",):
        prof = lib.get(key)
        for mode in prof.modes:
            plain = LightState(0.8, (1, 0.2, 0))
            dressed = LightState(0.8, (1, 0.2, 0), gobo=3, gobo_spin=1.0, prism=True, focus=0.3)
            assert render_mode(mode, plain) == render_mode(mode, dressed)


def test_a_rotating_wheel_is_driven_when_there_are_two():
    prof = {"name": "Two wheels", "categories": ["Moving Head"], "availableChannels": {
        "Gobo Wheel 1": {"capabilities": [{"dmxRange": [0, 9], "type": "WheelSlot", "slotNumber": 1},
                                          {"dmxRange": [10, 19], "type": "WheelSlot", "slotNumber": 2}]},
        "Rotating Gobo Wheel": {"capabilities": [{"dmxRange": [0, 9], "type": "WheelSlot", "slotNumber": 1},
                                                 {"dmxRange": [10, 19], "type": "WheelSlot", "slotNumber": 2}]},
        "Gobo Rotation": {"capabilities": [
            {"dmxRange": [0, 255], "type": "WheelSlotRotation", "speedStart": "slow CW", "speedEnd": "fast CW"}]}},
        "wheels": {"Gobo Wheel 1": {"slots": [{"type": "Open"}, {"type": "Gobo"}]},
                   "Rotating Gobo Wheel": {"slots": [{"type": "Open"}, {"type": "Gobo"}]}},
        "modes": [{"name": "3ch", "channels": ["Gobo Wheel 1", "Rotating Gobo Wheel", "Gobo Rotation"]}]}
    m = parse_profile("two", ofl_conv.normalize(prof, "Test")).mode("3ch")
    out = render_mode(m, LightState(1.0, (1, 1, 1), gobo=1, gobo_spin=0.5))
    assert out[0] <= 9 and 10 <= out[1] <= 19 and 100 < out[2] < 160


# ------------------------------------------------------------------ the engine's looks
def test_built_in_looks():
    assert beam_look("intro", 40.0, 7, {}) == (0, 0.0, False)
    assert beam_look("outro", 40.0, 7, {}) == (0, 0.0, False)
    gobo, spin, prism = beam_look("drop", 40.0, 7, {})
    assert 1 <= gobo <= GOBO_COUNT and spin == 0.0 and prism
    assert beam_look("break", 40.0, 7, {})[1] == pytest.approx(0.15)
    assert beam_look("groove", 40.0, 7, {})[2] is False
    within = {beam_look("groove", b, 7, {})[0] for b in (0.0, 10.0, PHRASE_BEATS - 1)}
    assert len(within) == 1, "one gobo through a phrase"
    assert beam_look("groove", PHRASE_BEATS, 7, {})[0] != beam_look("groove", 0.0, 7, {})[0], "a new one each phrase"


def test_an_effect_sets_its_own_gobo_spin_and_prism():
    assert beam_look("drop", 40.0, 7, {"gobo": "open", "prism": "off"}) == (0, 0.0, False)
    assert beam_look("intro", 40.0, 7, {"gobo": "change", "gobo_spin": "fast", "prism": "on"})[1:] == (0.6, True)
    eff = clean_effect({"name": "Spin", "layers": [{"base": "pulse"}], "gobo": "change", "gobo_spin": "slow",
                        "prism": ""})
    assert eff["gobo"] == "change" and eff["gobo_spin"] == "slow" and "prism" not in eff
    with pytest.raises(ValueError):
        clean_effect({"name": "Bad", "layers": [{"base": "pulse"}], "prism": "sideways"})


class Fixed(MusicSource):
    name = "xdj"

    def __init__(self, m):
        self.m = m

    def state(self, now=None):
        return self.m


def drop_at(beat):
    m = MusicState(playing=True, bpm=128.0, beat=beat, phrases=[Phrase("drop", 0, 256)])
    place_in_phrases(m)
    return m


def test_engine_puts_the_prism_in_during_a_drop_and_keeps_safety():
    eng = LiveEngine({"xdj": Fixed(drop_at(40.0))}, seed=3)
    eng.settings.music = "xdj"
    show = make_show(eng)
    out = eng.states(show, 100.0)
    assert out and all(st.prism and st.gobo >= 1 for st in out.values())
    eng.settings.blackout = True
    out = eng.states(show, 100.1)
    assert all(st.intensity == 0.0 for st in out.values()), "blackout still wins"
