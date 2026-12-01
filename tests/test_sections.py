"""Audio-only section detection: builds, drops, breakdowns and outros found from the sound
alone, snapped to the phrase grid, with a confidence the engine uses to go softer."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import section_eval  # noqa: E402
from beatwash.engine.core import UNSURE_LEVEL, LiveEngine  # noqa: E402
from beatwash.engine.music import MusicState, TrackInfo  # noqa: E402


def accuracy(name, bpm, noise, variant):
    truth, guess, confs, _, _ = section_eval.run_case(name, bpm, noise, variant)
    bars = [b for b in truth if b >= 4 and b in guess]
    right = [b for b in bars if guess[b] == truth[b]]
    core = [b for b in bars if truth[b] in ("build", "drop", "break")]
    core_right = [b for b in core if guess[b] == truth[b]]
    return len(right) / len(bars), len(core_right) / len(core), truth, guess, confs


@pytest.mark.parametrize("variant,noise", [(0, 0.0), (1, 0.01)])
def test_club_track_sections(variant, noise):
    """A full club track: intro, groove, build, drop, breakdown, build, drop, outro."""
    acc, core, truth, guess, _ = accuracy("club", 128, noise, variant)
    assert acc > 0.75 and core > 0.75, (acc, core)
    drops = [b for b in truth if truth[b] == "drop"]
    assert sum(guess.get(b) == "drop" for b in drops) / len(drops) > 0.8
    assert guess[max(truth) - 2] == "outro"


def test_section_changes_land_on_the_phrase_grid():
    """The 8-bar build and the drop after it start on the same 4-bar phrase grid, and the
    drop is called by the end of its second bar (a live tracker has to hear it first)."""
    audio, labels = section_eval.synth3(124, section_eval.LAYOUTS["club"])
    tr = section_eval.BeatTracker()
    bar_len = section_eval.SR * 60 / 124 * 4
    starts, called = {}, None
    for i in range(0, int(44 * bar_len), section_eval.HOP):
        tr.feed(audio[i:i + section_eval.HOP])
        if i > 30 * bar_len:
            m = tr.snapshot()
            starts.setdefault(m.section, m.section_start)
            if m.section == "drop" and called is None:
                called = i / bar_len
    assert called is not None and called < 42.5           # the drop starts at bar 40
    assert (starts["drop"] - starts["build"]) % 16 == pytest.approx(0, abs=0.5)


def test_unsure_guesses_are_flagged():
    _, _, truth, guess, confs = accuracy("hard-peak", 128, 0.01, 1)
    right = [confs[b] for b in guess if b >= 4 and guess[b] == truth[b]]
    wrong = [confs[b] for b in guess if b >= 4 and guess[b] != truth[b]]
    assert all(0.0 <= c <= 1.0 for c in confs.values())
    assert not wrong or sum(wrong) / len(wrong) < sum(right) / len(right)


def test_low_section_confidence_picks_a_softer_look():
    eng = LiveEngine({}, seed=1)
    track = TrackInfo("Hard track", "DJ", intensity=0.9)
    eng.music = MusicState(source="audio", playing=True, bpm=140, section="drop", track=track)
    assert eng._choose("drop", 0).intensity == pytest.approx(0.9)
    eng.music.section_confidence = 0.3
    scene = eng._choose("drop", 0)
    assert scene.intensity <= UNSURE_LEVEL
    from beatwash.engine.core import STROBE_EFFECTS
    assert not any(ly.effect in STROBE_EFFECTS for ly in scene.layers)
