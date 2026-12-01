"""The beat tracker holds the beat through breakdowns and builds, in a noisy room,
and follows the DJ to a new tempo."""

import collections

import numpy as np
import pytest

from audio_synth import synth2
from beatwash.engine.audio import HOP, SR, BeatTracker

LAYOUT = [("groove", 16), ("break", 8), ("build", 8), ("drop", 16)]


def phase_errors(audio, labels, bpm, after=10.0):
    bt, agg = BeatTracker(), collections.defaultdict(list)
    for i in range(0, len(audio), HOP):
        bt.feed(audio[i:i + HOP])
        t = (i + HOP) / SR
        if i % (HOP * 20) == 0 and t > after:
            s = bt.snapshot()
            truth = (t * bpm / 60) % 1.0
            agg[labels[min(int(t * bpm / 60), len(labels) - 1)]].append(abs(((s.beat % 1) - truth + .5) % 1 - .5))
    return bt, {k: float(np.percentile(v, 90)) for k, v in agg.items()}


@pytest.mark.parametrize("bpm,noise", [(124, 0.0), (128, 0.05), (140, 0.1)])
def test_beat_holds_through_break_and_build(bpm, noise):
    audio, labels = synth2(bpm, LAYOUT, noise=noise)
    bt, err = phase_errors(audio, labels, bpm)
    assert abs(bt.bpm - bpm) < 0.3
    # a tenth of a beat is about 45 ms at 128 BPM: lights still land with the music
    assert err["break"] < 0.1 and err["build"] < 0.1 and err["drop"] < 0.1, err


def test_follows_a_new_tempo():
    a1, _ = synth2(124, [("groove", 24)])
    a2, _ = synth2(128, [("groove", 24)], seed=2)
    audio = np.concatenate([a1, a2])
    bt = BeatTracker()
    switch = len(a1) / SR
    settled = None
    for i in range(0, len(audio), HOP):
        bt.feed(audio[i:i + HOP])
        t = (i + HOP) / SR
        if t > switch and settled is None and abs(bt.bpm - 128) < 0.3:
            settled = t - switch
    assert settled is not None and settled < 8.0


@pytest.mark.parametrize("bpm,noise", [(124, 0.0), (140, 0.1)])
def test_bar_line_snaps_to_the_drop(bpm, noise):
    """Start listening mid-bar: the tracker's bar guess is off until the kick comes back
    after the breakdown, then beat 1 of its bars matches the music's."""
    audio, labels = synth2(bpm, LAYOUT, noise=noise)
    skip = 2                                    # join two beats into the track
    audio = audio[int(skip * 60 / bpm * SR):]
    bt = BeatTracker()
    offsets = []
    for i in range(0, len(audio), HOP):
        bt.feed(audio[i:i + HOP])
        t = (i + HOP) / SR
        true_beat = t * bpm / 60 + skip
        if i % (HOP * 20) == 0 and labels[min(int(true_beat), len(labels) - 1)] == "drop":
            offsets.append((round(true_beat) - round(bt.snapshot().beat)) % 4)
    assert bt.downbeat_known
    assert offsets.count(0) / len(offsets) > 0.9
