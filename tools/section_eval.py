# SPDX-License-Identifier: GPL-3.0-or-later
"""How well audio alone finds song sections: build, drop, breakdown, outro and the rest.

    python tools/section_eval.py

Runs the beat tracker over synthetic test tracks (tests/audio_synth.py synth3) with
labelled sections, including the section maps of the show recordings, at a few tempos
and with room noise, and prints per-section recall, overall bar accuracy and CPU cost.
A bar counts as right when the tracker names its section by the middle of the next bar
(a live tracker can't know a bar's section before it has heard it).
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from audio_synth import SR, synth3  # noqa: E402
from beatwash.engine.audio import HOP, BeatTracker  # noqa: E402

SECTIONS = ("intro", "groove", "build", "drop", "break", "outro")
# Section maps of a few real-world shapes, plus those of the show recordings (tests/data/recordings).
LAYOUTS = {
    "club": [("intro", 16), ("groove", 16), ("build", 8), ("drop", 16), ("break", 8), ("build", 8), ("drop", 16), ("outro", 16)],
    "short-build": [("intro", 8), ("groove", 8), ("break", 4), ("build", 4), ("drop", 16), ("groove", 8), ("outro", 8)],
    "hard-peak": [("intro", 4), ("groove", 8), ("build", 4), ("drop", 12), ("break", 4), ("build", 4), ("drop", 8), ("outro", 4)],
    "soft-deep": [("intro", 8), ("groove", 12), ("break", 4), ("drop", 12), ("outro", 4)],
    "audio-only": [("groove", 8), ("build", 4), ("drop", 8), ("break", 4), ("drop", 8)],
}
# (layout, BPM, room noise, variant): variant 1 has kick-roll builds, bass under breaks and gentler drops
CASES = [(name, bpm, noise, var) for name in LAYOUTS
         for bpm, noise, var in ((124, 0.0, 0), (128, 0.01, 1), (140, 0.02, 0), (122, 0.01, 1))]


def run_case(name: str, bpm: float, noise: float, variant: int = 0, seed: int = 0):
    audio, labels = synth3(bpm, LAYOUTS[name], seed=seed, noise=noise, variant=variant)
    tr = BeatTracker()
    beat_len = SR * 60 / bpm
    bars = len(labels) // 4
    guess = {}
    confs = {}
    t0 = time.perf_counter()
    for i in range(0, len(audio), HOP):
        tr.feed(audio[i:i + HOP])
        pos = (i + HOP) / beat_len / 4          # bars heard so far
        bar = int(pos - 1.5)                    # the bar that ended half a bar ago
        if 0 <= bar < bars and bar not in guess and pos - 1.5 - bar > 0:
            m = tr.snapshot()
            guess[bar] = m.section
            confs[bar] = getattr(m, "section_confidence", 1.0)
    cpu = time.perf_counter() - t0
    truth = {b: labels[b * 4] for b in range(bars)}
    return truth, guess, confs, cpu, len(audio) / SR


def main() -> int:
    hit, tot = Counter(), Counter()
    core_hit = core_tot = 0
    cpu_s = audio_s = 0.0
    conf_right, conf_wrong = [], []
    per_variant = {0: [0, 0], 1: [0, 0]}
    for name, bpm, noise, var in CASES:
        truth, guess, confs, cpu, secs = run_case(name, bpm, noise, var)
        cpu_s += cpu
        audio_s += secs
        for b, want in truth.items():
            if b < 4 or b not in guess:        # the first bars find the tempo
                continue
            got = guess[b]
            tot[want] += 1
            hit[want] += got == want
            per_variant[var][0] += got == want
            per_variant[var][1] += 1
            (conf_right if got == want else conf_wrong).append(confs[b])
            if want in ("build", "drop", "break"):
                core_tot += 1
                core_hit += got == want
    total = sum(tot.values())
    print(f"{len(CASES)} tracks, {total} bars")
    for s in SECTIONS:
        if tot[s]:
            print(f"  {s:7s} {hit[s] / tot[s]:6.1%}  ({hit[s]}/{tot[s]} bars)")
    print(f"  all     {sum(hit.values()) / total:6.1%}")
    print(f"  build/drop/break {core_hit / core_tot:6.1%}")
    print(f"  plain tracks {per_variant[0][0] / per_variant[0][1]:6.1%}, harder tracks {per_variant[1][0] / per_variant[1][1]:6.1%}")
    if conf_right and conf_wrong:
        print(f"  mean confidence: right {sum(conf_right) / len(conf_right):.2f}, wrong {sum(conf_wrong) / len(conf_wrong):.2f}")
    print(f"  CPU: {cpu_s / audio_s * 100:.2f}% of one core (tracker only, {audio_s / 60:.1f} min of audio)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
