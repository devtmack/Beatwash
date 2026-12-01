# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the whole show offline for hours of simulated time and look for trouble.

    python tools/soak.py --hours 3

Drives the real engine and show loop from the XDJ simulator (with link drops) and
checks every frame: no exceptions, flash rate under the safety cap, strobe budget
respected, no long dark stretches while music plays, scenes keep changing, and how
long a frame takes to compute. The last pass also runs manual cue playbacks over the
engine (GO every 20 s, a moving fader, a strobe cue) and checks cue output against the
same limits.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from beatwash.engine.core import KEY_LOOK, LiveEngine  # noqa: E402
from beatwash.engine.music import SimMusic  # noqa: E402
from beatwash.fixtures import ProfileLibrary  # noqa: E402
from beatwash.outputs import FakeOutput  # noqa: E402
from beatwash.patch import Patch  # noqa: E402
from beatwash.safety import BUDGET_S, MAX_FLASH_HZ, WINDOW_S  # noqa: E402
from beatwash.show import Show  # noqa: E402
from beatwash.xdj.sim import XdjSim  # noqa: E402


def _cues():
    from beatwash.cues import CueEngine, clean_cue
    ce = CueEngine()
    pars = {f"par-{i}": {"intensity": 0.9, "color": [1, 0.2, 0]} for i in range(1, 5)}
    for cid, states, fade in (("wash", pars, 2.0),
                              ("hit", {"bar-1": {"intensity": 1, "color": [1, 1, 1], "strobe_hz": 10},
                                       "bar-2": {"intensity": 1, "color": [1, 1, 1], "strobe_hz": 10}}, 0.0),
                              ("low", {k: {**v, "intensity": 0.3} for k, v in pars.items()}, 1.0)):
        ce.cues[cid] = clean_cue({"id": cid, "name": cid, "fade": fade, "states": states})
    ce.configure(1, {"cues": ["wash", "hit", "low"]})
    ce.configure(2, {"cues": ["low"], "merge": "ltp"})
    return ce


def soak(hours: float, fps: float = 40.0, seed: int = 1, look: str = "Deep ocean", energy: str = "auto",
         cues: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        xdj = XdjSim(Path(tmp), t0=0.0, drop_link_every=900.0, seed=seed)
        eng = LiveEngine({"xdj": xdj, "sim": SimMusic(t0=0.0)}, seed=seed)
        eng.settings.look, eng.settings.energy = look, energy
        show = Show(Patch.load(ROOT / "shows" / "tmack-rig.json"), ProfileLibrary(), [FakeOutput()])
        show.set_source(eng)
        if cues:
            import math
            eng.manual = _cues()
            eng.manual.go(2, now=1.0)
        cue_problems = 0
        order = [f.id for f in show.patch.ordered()]
        prev_on = {fid: False for fid in order}
        edges = {fid: [] for fid in order}
        worst_rate, dark_run, worst_dark, scenes, last_scene = 0.0, 0.0, 0.0, 0, None
        strobe_spans, compute_ms = [], []
        dt = 1.0 / fps
        frames = int(hours * 3600 * fps)
        for k in range(frames):
            now = 1.0 + k * dt
            if cues:
                if k % int(20 * fps) == 0:
                    eng.manual.go(1, now=now)
                eng.manual.set_fader(2, 0.5 + 0.5 * math.sin(now / 7.0))
            t0 = time.perf_counter()
            show.compute(now=now)
            compute_ms.append((time.perf_counter() - t0) * 1000)
            assert show.source_errors == 0, show.last_error
            if eng.scene is not last_scene:
                scenes += 1
                last_scene = eng.scene
            lit = 0
            for fid in order:
                st = show.states.get(fid)
                on = bool(st and st.intensity > 0.5)
                lit += bool(st and st.intensity > 0.02)
                if on and not prev_on[fid]:
                    e = edges[fid]
                    e.append(now)
                    while e and e[0] < now - 1.0:
                        e.pop(0)
                    worst_rate = max(worst_rate, len(e))
                prev_on[fid] = on
            playing = eng.music.playing
            dark_run = dark_run + dt if (playing and lit == 0) else 0.0
            worst_dark = max(worst_dark, dark_run)
            strobe_spans.append(eng.guard.used(now))
            if cues:
                hz = [st.strobe_hz for st in show.states.values()]
                if max(hz, default=0) > MAX_FLASH_HZ or (not eng.strobe_allowed and any(hz)):
                    cue_problems += 1
        return {
            "cue_frames_over_limits": cue_problems,
            "hours": hours, "frames": frames, "scenes": scenes,
            "worst_flashes_in_1s": worst_rate, "worst_dark_s": round(worst_dark, 2),
            "max_strobe_s_in_window": round(max(strobe_spans), 1),
            "compute_ms_median": round(statistics.median(compute_ms), 3),
            "compute_ms_p99": round(sorted(compute_ms)[int(len(compute_ms) * 0.99)], 3),
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--fps", type=float, default=40.0)
    args = ap.parse_args()
    bad = 0
    for look, energy, cues in (("Deep ocean", "auto", False), (KEY_LOOK, "peak", False), ("Fire", "chill", False),
                               ("Deep ocean", "auto", True)):
        r = soak(args.hours, args.fps, look=look, energy=energy, cues=cues)
        print(look, energy, "with cues" if cues else "", r)
        problems = []
        if r["cue_frames_over_limits"]:
            problems.append("cue output broke a strobe limit")
        # a flash counts on its rising edge; allow one extra for window alignment
        if r["worst_flashes_in_1s"] > MAX_FLASH_HZ + 1:
            problems.append("flash rate over the cap")
        if r["max_strobe_s_in_window"] > BUDGET_S + 1:
            problems.append(f"strobe budget exceeded ({WINDOW_S:.0f} s window)")
        if r["worst_dark_s"] > 4.0:
            problems.append("rig dark for more than 4 s while music played")
        if r["scenes"] < args.hours * 20:
            problems.append("too few scene changes")
        if r["compute_ms_p99"] > 10:
            problems.append("frames too slow")
        for p in problems:
            print("  PROBLEM:", p)
        bad += len(problems)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
