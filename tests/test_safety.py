"""Hands-off guardrails: strobe limits, a crash-proof show loop, settings that survive a restart."""

from pathlib import Path

from beatwash.engine.core import LiveEngine, Settings
from beatwash.engine.effects import Ctx, Layer, apply_layers
from beatwash.engine.music import MusicState, SimMusic
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.safety import MAX_FLASH_HZ, StrobeGuard, max_per_beat
from beatwash.show import SAFE_LOOK, Show, Source
from beatwash.system import port_in_use

RIG = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"


def make_show(source):
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(source)
    return show


def flashes_per_second(layer, bpm, seconds=4.0, fps=200):
    """Count off->on edges of fixture 0 over time at a given tempo."""
    edges, prev = 0, False
    for k in range(int(seconds * fps)):
        t = k / fps
        m = MusicState(playing=True, bpm=bpm, beat=t * bpm / 60, section="build", section_start=0,
                       section_beats=32)
        m.section_start, m.section_beats = m.beat - 31.9, 32     # near the end of a build
        ctx = Ctx(n=1, xs=[0.0], groups=[[]], music=m, palette=[(1, 1, 1)], seed=1, beat0=0)
        on = apply_layers(ctx, [layer])[1][0] > 0
        edges += on and not prev
        prev = on
    return edges / seconds


def test_max_per_beat_caps_flash_rate():
    assert max_per_beat(120, 4) == 4                    # 8 Hz is fine
    assert max_per_beat(174, 8) * 174 / 60 <= MAX_FLASH_HZ
    assert max_per_beat(900, 4) == 1                     # never below one per beat


def test_strobe_effects_never_exceed_cap():
    for layer in (Layer("strobe", {"per_beat": 16}), Layer("strobe_ramp")):
        for bpm in (128, 150, 174):
            assert flashes_per_second(layer, bpm) <= MAX_FLASH_HZ + 0.5, (layer.effect, bpm)


def test_strobe_budget_rests_and_recovers():
    g = StrobeGuard(window_s=60, budget_s=10)
    t, allowed = 0.0, True
    while allowed and t < 30:
        t += 0.025
        allowed = g.tick(t, True)
    assert 9.5 <= t <= 10.5                              # cut off once the budget is spent
    while not g.tick(t, True):                           # still asking: stays off until the window clears
        t += 0.025
        assert t < 120
    assert g.used(t) <= 5.0


def test_manual_strobe_lets_go():
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, seed=2)
    show = make_show(eng)
    eng.settings.strobe = True
    t = 30.0
    while eng.settings.strobe and t < 60:
        show.compute(now=t)
        t += 0.025
    assert not eng.settings.strobe and 39.5 < t < 41    # off by itself after 10 s


class Broken(Source):
    name = "broken"

    def states(self, show, now):
        raise ZeroDivisionError("boom")


def test_broken_source_falls_back_to_safe_look():
    show = make_show(Broken())
    show.tick()
    show.tick()
    assert show.source_errors == 2 and "boom" in show.last_error
    assert all(s.intensity == SAFE_LOOK.intensity for s in show.states.values())
    assert any(any(fr) for fr in show.frames.values())  # the rig is lit, not dark or frozen


def test_settings_survive_restart(tmp_path):
    p = tmp_path / "settings.json"
    eng = LiveEngine({}, settings_path=p)
    eng.settings.look, eng.settings.energy, eng.settings.strobe = "Fire", "peak", True
    eng.save_settings()
    again = LiveEngine({}, settings_path=p)
    assert again.settings.look == "Fire" and again.settings.energy == "peak"
    assert again.settings.strobe is False                # momentary buttons don't come back


def test_bad_settings_file_is_ignored(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"look": "Nope", "energy": 5')
    assert Settings.load(p) == Settings()


def test_port_in_use():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    try:
        assert port_in_use("127.0.0.1", s.getsockname()[1])
    finally:
        s.close()


def test_short_soak_is_clean():
    """Ten simulated minutes through the real engine: no errors, strobes well inside budget."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("soak", Path(__file__).resolve().parent.parent / "tools" / "soak.py")
    soak = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(soak)
    r = soak.soak(10 / 60, fps=20)
    assert r["scenes"] >= 10
    assert r["worst_dark_s"] < 4.0
    assert r["max_strobe_s_in_window"] < 35      # normal shows shouldn't lean on the safety budget
