# SPDX-License-Identifier: GPL-3.0-or-later
"""Short synthetic show recordings for the golden tests in test_recorder.py.

    python tests/recording_synth.py      # rewrites tests/data/recordings/*.jsonl

Each one runs the real engine over a made-up track with the recorder on, in simulated
time, so the files are exactly what a session would write.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from beatwash.engine.core import LiveEngine  # noqa: E402
from beatwash.engine.music import MusicState, SimMusic  # noqa: E402
from beatwash.engine.recorder import ShowRecorder  # noqa: E402
from beatwash.fixtures import ProfileLibrary  # noqa: E402
from beatwash.outputs import FakeOutput  # noqa: E402
from beatwash.patch import Patch  # noqa: E402
from beatwash.show import Show  # noqa: E402

RIG = ROOT / "shows" / "tmack-rig.json"
OUT = ROOT / "tests" / "data" / "recordings"
FPS = 25


class Track(SimMusic):
    def __init__(self, layout, phrases=True, **kw):
        self.LAYOUT = layout
        super().__init__(t0=0.0, **kw)
        self.with_phrases = phrases

    def state(self, now=None):
        m = super().state(now)
        if not self.with_phrases:          # like room audio: sections, no phrase map, no title
            m.phrases, m.track = [], type(m.track)()
            m.beats_to_drop = m.beats_to_next = None
            m.next_section = ""
        return m


SETS = {
    "hard-peak": dict(layout=[("intro", 4), ("groove", 8), ("build", 4), ("drop", 12), ("break", 4), ("build", 4),
                              ("drop", 8), ("outro", 4)],
                      bpm=134.0, title="Synthetic hard track", artist="Beatwash tests", key="5A"),
    "soft-deep": dict(layout=[("intro", 8), ("groove", 12), ("break", 4), ("drop", 12), ("outro", 4)],
                      bpm=118.0, title="Synthetic deep track", artist="Beatwash tests", key="9B"),
    "audio-only": dict(layout=[("groove", 8), ("build", 4), ("drop", 8), ("break", 4), ("drop", 8)],
                       bpm=126.0, phrases=False),
}


def engine_for(music) -> tuple:
    eng = LiveEngine({"sim": music}, seed=7)
    eng.settings.music = "sim"
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)
    return eng, show


def make(name: str, folder: Path = OUT) -> Path:
    spec = dict(SETS[name])
    layout, phrases = spec.pop("layout"), spec.pop("phrases", True)
    mood = "low" if name == "soft-deep" else "high"
    music = Track(layout, phrases=phrases, **spec)
    music.track.mood = mood
    eng, show = engine_for(music)
    rec = ShowRecorder(folder)
    eng.recorder = rec
    rec.start(0.0)
    seconds = music.length * 60.0 / music.bpm
    for k in range(int(seconds * FPS)):
        show.compute(now=k / FPS)
    rec.stop()
    path = folder / f"{name}.jsonl"
    rec.file.replace(path)
    return path


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for n in SETS:
        print(make(n))
