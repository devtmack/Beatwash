"""Per-track intensity: soft tracks stay gentle and don't strobe, hard ones do."""

from beatwash.engine.core import HARDNESS, PEAK_EXTRAS, RECIPES, STROBE_EFFECTS, LiveEngine, Settings
from beatwash.engine.intensity import label, score, wave_stats
from beatwash.engine.music import MusicState, Phrase, TrackInfo
from beatwash.xdj.anlz import build_anlz, build_pwv3, read_waveform
from beatwash.xdj.sim import XdjSim, synth_wave

PHRASES = [Phrase("intro", 0, 64), Phrase("build", 64, 32), Phrase("drop", 96, 64), Phrase("break", 160, 32)]


def strobes(scene):
    return [ly.effect for ly in scene.layers if ly.effect in STROBE_EFFECTS]


def engine_for(track: TrackInfo, energy="auto", seed=3) -> LiveEngine:
    eng = LiveEngine({}, Settings(energy=energy), seed=seed)
    eng.music = MusicState(playing=True, bpm=track.bpm or 126, energy=1.0, track=track)
    return eng


SOFT = TrackInfo(title="Slow one", mood="low", bpm=98, genre="Deep House")
HARD = TrackInfo(title="Loud one", mood="high", bpm=140, genre="Dubstep")


def test_score_orders_tracks_sensibly():
    soft = score("low", 98, "Deep House").score
    mid = score("mid", 122, "").score
    hard = score("high", 140, "Dubstep").score
    assert soft < mid < hard
    assert label(soft) == "Soft" and label(hard) == "Hard"
    assert 0.0 <= soft and hard <= 1.0


def test_waveform_round_trip_and_drop_lift(tmp_path):
    loud = synth_wave(PHRASES, 128, 0.3)
    flat = synth_wave(PHRASES, 128, 0.0)
    path = tmp_path / "ANLZ0000.EXT"
    path.write_bytes(build_anlz([build_pwv3(loud)]))
    assert read_waveform(path) == loud
    a, b = wave_stats(loud, PHRASES, 128), wave_stats(flat, PHRASES, 128)
    assert a.drop_loud - a.rest_loud > b.drop_loud - b.rest_loud
    assert score("mid", 128, "", a).score > score("mid", 128, "", b).score


def test_no_drop_means_no_wave_stats():
    assert wave_stats(synth_wave(PHRASES[:2], 128, 0.3), PHRASES[:2], 128) is None


def test_soft_track_does_not_strobe_in_auto():
    eng = engine_for(SOFT)
    for _ in range(12):
        assert not strobes(eng._choose("build", 0))
        assert not strobes(eng._choose("drop", 0))


def test_hard_track_strobes_builds_and_drops_in_auto():
    eng = engine_for(HARD)
    assert all(strobes(eng._choose("build", 0)) for _ in range(6))
    assert any(ly is PEAK_EXTRAS["drop"][0] for ly in eng._choose("drop", 0).layers)


def test_energy_knob_overrides_the_track():
    assert all(strobes(engine_for(SOFT, "peak")._choose("build", 0)) for _ in range(3))
    eng = engine_for(HARD, "chill")
    assert not any(strobes(eng._choose(s, 0)) for s in ("build", "drop") for _ in range(6))


def test_soft_tracks_get_gentler_looks():
    eng = engine_for(SOFT)
    hard = HARDNESS["drop"]
    assert len(hard) == len(RECIPES["drop"])
    picks = [eng._choose("drop", b) for b in range(0, 400, 16)]
    for sc in picks:
        i = RECIPES["drop"].index(sc.layers[:len(sc.layers)]) if sc.layers in RECIPES["drop"] else None
        assert i is None or hard[i] <= 0.55
    eng = engine_for(HARD)
    picks = [eng._choose("drop", b) for b in range(0, 400, 16)]
    assert all(sc.intensity >= 0.68 for sc in picks)


def test_sim_set_has_a_soft_and_a_hard_track(tmp_path):
    sim = XdjSim(tmp_path)
    by_title = {t[0].title: t[0] for t in sim.tracks}
    assert label(by_title["Example Track D"].intensity) == "Soft"
    assert label(by_title["Example Track C"].intensity) == "Hard"
    assert any("level" in w for w in by_title["Example Track C"].intensity_why)


def test_describe_explains_the_choice():
    eng = engine_for(HARD)
    eng._choose("drop", 0)
    d = eng._describe_intensity(eng.music)
    assert d["label"] == "Hard" and d["strobes"] and d["drop_strobe"]
    assert any("BPM" in w for w in d["why"])
    d = engine_for(SOFT)._describe_intensity(engine_for(SOFT).music)
    assert d["label"] == "Soft" and not d["strobes"]
