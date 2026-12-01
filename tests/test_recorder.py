# SPDX-License-Identifier: GPL-3.0-or-later
"""Show recorder and replay: what gets written, replay as a music source, and golden scene choices."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from beatwash.engine.core import LiveEngine, Settings
from beatwash.engine.music import MusicState, SimMusic, TrackInfo
from beatwash.engine.recorder import RecordingMusic, ShowRecorder, list_recordings, load, safe_text
from beatwash.fixtures import ProfileLibrary
from beatwash.outputs import FakeOutput
from beatwash.patch import Patch
from beatwash.show import Show

ROOT = Path(__file__).resolve().parent.parent
RIG = ROOT / "shows" / "tmack-rig.json"
RECORDINGS = ROOT / "tests" / "data" / "recordings"
GOLDEN = RECORDINGS / "golden.json"
NAMES = ("hard-peak", "soft-deep", "audio-only")
FPS = 25


def replay_scenes(name: str) -> list:
    """Run the engine from a recording, in simulated time, and list the scenes it picks."""
    src = RecordingMusic(RECORDINGS)
    src.open(f"{name}.jsonl")
    eng = LiveEngine({"recording": src}, seed=7)
    eng.settings.music = "recording"
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)
    seconds = load(RECORDINGS / f"{name}.jsonl")["seconds"]
    out, last = [], None
    for k in range(int(seconds * FPS)):
        show.compute(now=k / FPS)
        if eng.scene is not last:
            last = eng.scene
            out.append([round(k / FPS, 2), last.section, [ly.effect for ly in last.layers], last.transition])
    return out


@pytest.mark.parametrize("name", NAMES)
def test_replay_matches_the_recorded_choices(name):
    recorded = [[d["section"], d["layers"], d["transition"]] for d in load(RECORDINGS / f"{name}.jsonl")["scenes"]]
    replayed = [s[1:] for s in replay_scenes(name)]
    assert replayed == recorded


def test_golden_scene_choices():
    """The engine's choices for each recording. A change here means the auto show looks
    different for the same music: if that's intended, rerun with BEATWASH_UPDATE_GOLDEN=1."""
    got = {n: replay_scenes(n) for n in NAMES}
    if os.environ.get("BEATWASH_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(json.dumps(got, indent=1) + "\n")
    want = json.loads(GOLDEN.read_text())
    for n in NAMES:
        assert got[n] == want[n], n


def test_recording_holds_no_paths_or_audio(tmp_path):
    rec = ShowRecorder(tmp_path)
    rec.start(0.0)
    m = MusicState(source="rekordbox", playing=True, bpm=124, beat=10.2, energy=0.5,
                   track=TrackInfo(title="C:\\Users\\dj\\Music\\Secret Mix.mp3", artist="/home/dj/Artist"))
    rec.tick(1.0, m, "rekordbox", None)
    rec.stop()
    text = (tmp_path / list_recordings(tmp_path)[0]["name"]).read_text()
    assert "Users" not in text and "/home" not in text
    assert "Secret Mix.mp3" in text
    keys = set()
    for line in text.splitlines():
        keys |= set(json.loads(line))
    assert not keys & {"audio", "samples", "path", "file"}
    assert safe_text("a/b\\c.wav") == "c.wav"


def test_recorder_writes_once_a_beat_and_on_changes(tmp_path):
    sim = SimMusic(bpm=120, t0=0.0)
    eng = LiveEngine({"sim": sim}, seed=1)
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)
    eng.recorder = ShowRecorder(tmp_path)
    eng.recorder.start(0.0)
    for k in range(10 * FPS):                # 10 s at 120 BPM = 20 beats
        show.compute(now=k / FPS)
    eng.recorder.stop()
    rec = load(eng.recorder.file)
    assert 20 <= len(rec["samples"]) <= 24
    assert len(rec["tracks"]) == 1 and rec["tracks"][0]["track"]["title"] == "Simulated track"
    assert rec["scenes"] and rec["scenes"][0]["section"] == "intro"


def test_replay_loops_and_keeps_time():
    src = RecordingMusic(RECORDINGS)
    src.open("hard-peak.jsonl")
    a = src.state(100.0)
    b = src.state(100.5)
    assert a.playing and a.track.title == "Synthetic hard track"
    assert abs((b.beat - a.beat) - 0.5 * 134 / 60) < 1e-6
    length = load(RECORDINGS / "hard-peak.jsonl")["seconds"] + 0.5
    c = src.state(100.0 + length)
    assert abs(c.beat - a.beat) < 1e-6


def test_replay_never_saved_as_the_music_source(tmp_path):
    st = Settings(music="recording")
    st.save(tmp_path / "settings.json")
    assert Settings.load(tmp_path / "settings.json").music == "auto"


def test_bad_recording_names_are_refused(tmp_path):
    src = RecordingMusic(tmp_path)
    with pytest.raises(ValueError):
        src.open("../settings.json")
    with pytest.raises(ValueError):
        src.open()                           # nothing recorded yet
    assert src.state(1.0).playing is False


def test_recorder_error_never_stops_the_frame(tmp_path):
    eng = LiveEngine({"sim": SimMusic(t0=0.0)}, seed=1)
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)

    class Broken(ShowRecorder):
        def tick(self, *a):
            raise OSError("disk full")
    eng.recorder = Broken(tmp_path)
    eng.recorder.start(0.0)
    show.compute(now=1.0)
    assert len(show.states) == 6 and not eng.recorder.on


def test_recordings_api(tmp_path):
    from fastapi.testclient import TestClient
    from beatwash.server import create_app
    rec_dir = tmp_path / "recordings"
    eng = LiveEngine({"sim": SimMusic(t0=0.0), "recording": RecordingMusic(rec_dir)}, seed=1)
    eng.recorder = ShowRecorder(rec_dir)
    show = Show(Patch.load(RIG), ProfileLibrary(), [FakeOutput()])
    show.set_source(eng)
    c = TestClient(create_app(show, tmp_path / "profiles", {}, engine=eng))
    assert c.get("/api/recordings").json()["files"] == []
    r = c.post("/api/recordings", json={"record": True}).json()
    assert r["recording"]["on"] and r["recording"]["file"].startswith("set-")
    show.compute()
    r = c.post("/api/recordings", json={"record": False}).json()
    assert not r["recording"]["on"] and len(r["files"]) == 1
    r = c.post("/api/recordings", json={"play": r["files"][0]["name"]}).json()
    assert r["replay"]["file"] == r["files"][0]["name"]
    assert c.post("/api/recordings", json={"play": "../x.jsonl"}).status_code == 400
