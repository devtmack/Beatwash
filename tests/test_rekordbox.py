"""The rekordbox desktop reader, against a synthetic rekordbox process.

The simulator lays memory out like a C++ app (static globals, per-deck heap objects,
decoys, pointer noise); "build 3" moves the globals and grows the player struct, which is
what a rekordbox update does to a reader.
"""

import hashlib
import json
import os
import re
import socket
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from beatwash.engine.music import Phrase
from beatwash.rekordbox import NOTICE
from beatwash.rekordbox import __main__ as rekordbox_cli
from beatwash.rekordbox import memory
from beatwash.rekordbox.chains import Chain, PointerMap, Snapshot, reverse_scan
from beatwash.rekordbox.discover import Discovery, MasterLearner, parse_track_info
from beatwash.rekordbox.offsets import OffsetStore, OffsetTable, load_seeds, parse_rkbx_wave, same_release
from beatwash.rekordbox.outputs import OscOutput, osc_message, parse_osc
from beatwash.rekordbox.reader import RekordboxReader, _DeckTrack
from beatwash.rekordbox.recording import PollRecorder
from beatwash.rekordbox.sim import SimClock, SimRekordbox, write_track
from beatwash.rekordbox.source import RekordboxMusic
from beatwash.rekordbox.tracks import TrackFacts, TrackLibrary, title_artist
from beatwash.xdj.anlz import GridBeat, build_anlz, build_ppth, build_pqtz, read_grid, read_song_path

PKG = Path(__file__).resolve().parent.parent / "beatwash" / "rekordbox"


@pytest.fixture
def tracks(tmp_path):
    return (write_track(tmp_path, "Alpha", "DJ One", 124.0),
            write_track(tmp_path, "Bravo", "DJ Two", 128.0),
            write_track(tmp_path, "Charlie", "DJ Three", 140.0))


def table_text(table):
    return [{k: c.text() for k, c in d.items()} for d in table.decks]


def expected_text(sim, n=None):
    e = sim.expected_chains()
    n = n or len(sim.decks)
    return [{"playhead": e["playhead"][i], "bpm": e["bpm"][i], "anlz_path": e["anlz_path"][i],
             "track_info": e["track_info"][i]} for i in range(n)]


def run(reader, clock, seconds, hz=50):
    for _ in range(int(seconds * hz)):
        reader.step()
        clock.sleep(1.0 / hz)


# ------------------------------------------------------------------ analysis files
def test_beat_grid_and_song_path_round_trip(tmp_path):
    f = tmp_path / "ANLZ0000.DAT"
    f.write_bytes(build_anlz([build_ppth("C:/Music/01 - Artist - Title.mp3"),
                              build_pqtz([(1, 120.0, 0.1), (2, 120.0, 0.6), (3, 120.0, 1.1)])]))
    grid = read_grid(f)
    assert [(b.beat_in_bar, b.bpm, b.seconds) for b in grid] == [(1, 120.0, 0.1), (2, 120.0, 0.6), (3, 120.0, 1.1)]
    assert read_song_path(f) == "C:/Music/01 - Artist - Title.mp3"
    assert title_artist("C:/Music/01 - Artist - Title.mp3") == ("Title", "Artist")
    facts = TrackLibrary().get(str(f))
    beat, in_bar = facts.beat_at(0.85)
    assert beat == pytest.approx(1.5) and in_bar == 1 and facts.bpm == 120.0


def test_track_info_text_parses():
    assert parse_track_info("Title: A\nArtist: B\nAlbum: C") == ("A", "B", "C")
    assert parse_track_info("Titel: A\nKünstler: B\n") == ("A", "B", "")


# ------------------------------------------------------------------ offsets
def test_published_offsets_parse_and_shapes():
    seeds = load_seeds()
    assert [s.version for s in seeds] == ["7.2.2", "7.2.14.0"]
    s = seeds[0]
    assert len(s.decks) == 4 and s.master.text() == "5737C48 20 278 124"
    assert s.decks[1]["bpm"].text() == "564B038 8 2B0 1A0"
    assert s.decks[0]["track_info"].text() == "5737C48 20 410 80 168 F0 0"
    assert same_release("7.2.14.0", "7.2.14") and not same_release("7.2.14", "7.2.1")


def test_table_json_round_trip_and_store(tmp_path):
    t = load_seeds()[0]
    t.build, t.confirmed = "7.2.2-abc", True
    store = OffsetStore(tmp_path / "offsets")
    store.save(t)
    back = store.load("7.2.2-abc")
    assert back.origin == "cache" and table_text(back) == table_text(t) and back.master == t.master
    assert store.hints("7.2.2.0")[0].build == "7.2.2-abc"
    store.forget("7.2.2-abc")
    assert store.load("7.2.2-abc") is None


def test_chain_follows_pointers(tracks):
    sim = SimRekordbox(build=1)
    sim.load(0, tracks[0])
    c = Chain.parse(sim.expected_chains()["anlz_path"][0])
    assert memory.read_cstr(sim, c.resolve(sim)) == str(tracks[0].anlz_dat)
    assert Chain.parse(sim.expected_chains()["anlz_path"][2]).empty_slot(sim)      # deck 3: nothing loaded
    assert Chain((0x7FFF0, 8), 0).resolve(sim) is None


def test_pointer_scan_finds_the_real_chain(tracks):
    sim = SimRekordbox(build=1)
    sim.load(0, tracks[0])
    want = Chain.parse(sim.expected_chains()["track_info"][0])
    found = reverse_scan(PointerMap(Snapshot(sim)), want.resolve(sim), max_depth=6, max_final=0x40)
    assert want in found


# ------------------------------------------------------------------ discovery
@pytest.mark.parametrize("build", [1, 3, 6])
def test_discovery_learns_a_new_build_unattended(tracks, build):
    """No offsets for this build: learned from a DJ loading two tracks and playing one."""
    clock = SimClock()
    sim = SimRekordbox(build=build, clock=clock)
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    sim.set_pitch(1, 0.03)
    sim.play(1)
    clock.sleep(20)
    out = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds()).run()
    assert out.stage == "found", out.notes
    assert table_text(out.table) == expected_text(sim)
    assert out.table.confirmed and not out.table.deck_numbers_assumed


@pytest.mark.parametrize(("encoding", "fmt", "scale", "layout"), [
    ("f32", "f", 1, "local"),
    ("f64", "d", 1, "local"),
    ("i32_x100", "i", 100, "local"),
    ("i32_x1000", "i", 1000, "local"),
    ("f32", "f", 1, "wide"),
    ("f64", "d", 1, "linked"),
])
def test_tempo_discovery_polls_and_reuses_cache(tmp_path, tracks, monkeypatch, encoding, fmt, scale, layout):
    from beatwash.rekordbox.__main__ import write_report

    clock = SimClock()
    sim = SimRekordbox(build=3, clock=clock)
    players = sim.players
    if layout == "wide":
        sim.players = [sim._alloc(0x1500) for _ in players]
        for deck, player in zip(sim._deck_objs, sim.players):
            sim._wp(deck + sim.f_player, player)
    targets = [sim._alloc(0x100) for _ in players] if layout == "linked" else sim.players
    offset = {"local": sim.f_bpm + 4, "wide": 0x1100, "linked": 0x34}[layout]
    sync = sim._sync

    def sync_tempo():
        sync()
        for player, target, deck in zip(sim.players, targets, sim.decks):
            sim._w(player + sim.f_bpm, bytes(12))
            if layout == "linked":
                sim._wp(player + sim.f_bpm, target)
            bpm = deck.track.bpm * (1 + deck.pitch) if deck.track else 0
            value = round(bpm * scale) if fmt == "i" else bpm
            sim._w(target + offset, struct.pack("<" + fmt, value))

    monkeypatch.setattr(sim, "_sync", sync_tempo)
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    sim.set_pitch(1, 0.031)
    sim.play(1)
    if layout == "linked":
        sim.add_preview_clocks(tracks[1].bpm)
    clock.sleep(12)

    def reader():
        return RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now,
                               sleep=clock.sleep, capture_discovery=True)

    live = reader()
    live.step()
    assert live.state == "reading", live.notes
    assert live.table.tempo_encoding == encoding
    for i, target in enumerate(targets):
        assert live.table.chain(i, "bpm").resolve(sim) == target + offset
    assert live.readings()[1].bpm == pytest.approx(tracks[1].bpm * 1.031, abs=0.005)
    report = tmp_path / "rekordbox-check.json"
    assert write_report(live, report)
    captured = json.loads(report.read_text(encoding="utf-8"))["discovery"]
    assert any(t["encoding"] == encoding and (t["pointer_offset"] is not None) == (layout == "linked")
               for c in captured["candidates"] for t in c["grid_matches"])

    if layout == "local" and encoding == "f32":
        cache_path, = (tmp_path / "offsets").glob("*.json")
        legacy = json.loads(cache_path.read_text(encoding="utf-8"))
        del legacy["tempo_encoding"]
        cache_path.write_text(json.dumps(legacy), encoding="utf-8")

    cached = reader()
    cached.step()
    assert cached.table.origin == "cache"
    assert cached.table.tempo_encoding == encoding
    assert cached.readings()[1].bpm == pytest.approx(live.readings()[1].bpm)


def test_failed_discovery_captures_numeric_playhead_neighbours(tmp_path, tracks):
    from beatwash.rekordbox.__main__ import write_report

    clock = SimClock()
    sim = SimRekordbox(clock=clock)
    sim.load(0, tracks[0])
    sim.play(0)
    clock.sleep(10)
    lying = write_track(tmp_path / "other", "Alpha", "DJ One", 99.0)
    tracks[0].anlz_dat.write_bytes(lying.anlz_dat.read_bytes())
    reader = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now,
                             sleep=clock.sleep, capture_discovery=True)
    reader.step()
    assert reader.table is None
    assert "motion detected" in reader.detail
    assert "scaled integer tempos" in reader.detail
    report = tmp_path / "rekordbox-check.json"
    assert write_report(reader, report)
    payload = json.loads(report.read_text(encoding="utf-8"))
    found = payload["discovery"]["candidates"]
    assert payload["table"] is None and found
    assert any(v["bpm"] == tracks[0].bpm for c in found for v in c["nearby_values"])
    assert all(not c["grid_matches"] for c in found)

    sim.play(0, False)
    clock.sleep(10)
    reader.step()
    assert "no moving playhead detected" in reader.detail
    assert reader.discovery_report["candidates"] == found


def test_discovery_waits_for_a_track_then_for_play(tracks):
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    d = lambda: Discovery(sim, TrackLibrary(), clock.now, clock.sleep).run()
    assert d().stage == "waiting_for_track"
    sim.load(0, tracks[0])
    assert d().stage == "waiting_for_play"
    sim.play(0)
    clock.sleep(10)
    assert d().stage == "found"


def test_discovery_ignores_a_tempo_that_disagrees_with_the_grid(tmp_path, tracks):
    """A value that moves like a playhead but whose neighbour isn't grid tempo x speed is
    not taken: the beat grid cross-check is what makes discovery trustworthy."""
    clock = SimClock()
    sim = SimRekordbox(build=1, clock=clock)
    sim.load(0, tracks[0])
    sim.play(0)
    clock.sleep(10)
    lying = write_track(tmp_path / "other", "Alpha", "DJ One", 99.0)      # same file name, wrong grid
    tracks[0].anlz_dat.write_bytes(lying.anlz_dat.read_bytes())
    out = Discovery(sim, TrackLibrary(), clock.now, clock.sleep).run()
    assert out.stage == "failed" and out.table is None


def test_master_deck_is_learned_from_play(tracks):
    clock = SimClock()
    sim = SimRekordbox(build=3, clock=clock)
    sim.load(0, tracks[0]); sim.load(1, tracks[1])
    sim.play(0)
    clock.sleep(10)
    table = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds()).run().table
    learner = MasterLearner(MasterLearner.candidates_from(load_seeds(), table))
    for deck in (0, 1, 0, 1):
        sim.play(deck); sim.play(1 - deck, False); sim.set_master(deck)
        for _ in range(12):
            learner.observe(sim, [deck])
    assert learner.best().text() == sim.expected_chains()["master"][0]


# ------------------------------------------------------------------ the reader
def test_reader_is_off_until_turned_on(tmp_path):
    calls = []
    r = RekordboxReader(tmp_path, opener=lambda: calls.append(1))
    r.step()
    assert r.status()["state"] == "off" and not calls
    assert "Read-only" in NOTICE


def test_reader_learns_caches_and_follows_a_set(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(build=4, clock=clock)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r, clock, 1)
    assert r.state == "learning"
    sim.load(0, tracks[0]); sim.play(0)
    run(r, clock, 12)
    assert r.state == "reading" and r.table.origin == "discovered"
    assert list((tmp_path / "offsets").glob("*.json"))
    sim.load(1, tracks[1]); sim.set_pitch(1, -0.02); sim.play(1)
    run(r, clock, 8)
    sim.play(0, False); sim.set_master(1)
    run(r, clock, 4)
    decks = {d.deck: d for d in r.readings()}
    assert len(decks) == 4
    a, b = decks[1], decks[2]
    assert (a.title, a.artist, a.playing) == ("Alpha", "DJ One", False)
    assert (b.title, b.artist, b.playing, b.master) == ("Bravo", "DJ Two", True, True)
    assert b.bpm == pytest.approx(128.0 * 0.98, abs=0.01) and b.original_bpm == 128.0
    assert b.seconds == pytest.approx(12 * 0.98, abs=0.1)
    assert 0 <= b.beat_in_bar <= 3 and b.phrase
    assert r.table.confirmed
    deck = r.xdj_decks()[2]
    assert deck.playing and deck.master and deck.track.title == "Bravo"


def test_reader_reuses_the_saved_table_without_learning(tmp_path, tracks, monkeypatch):
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[0]); sim.play(0)
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r, clock, 2)
    assert r.state == "reading"

    def boom(*a, **k):
        raise AssertionError("should not have to learn again")
    monkeypatch.setattr(Discovery, "run", boom)
    r2 = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r2, clock, 1)
    assert r2.state == "reading" and r2.table.origin == "cache"


def test_reader_relearns_after_a_rekordbox_update(tmp_path, tracks):
    """rekordbox updated but the build looks the same to us (worst case): the saved table
    now reads nonsense, so it's dropped and the new layout is learned."""
    clock = SimClock()
    old = SimRekordbox(build=1, clock=clock, version="7.9.9")
    old.load(0, tracks[0]); old.play(0)
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: old, now=clock.now, sleep=clock.sleep)
    run(r, clock, 2)
    assert r.state == "reading"
    new = SimRekordbox(build=3, clock=clock, version="7.9.9")
    new.load(0, tracks[1]); new.play(0)
    clock.sleep(10)
    r2 = RekordboxReader(tmp_path, enabled=True, opener=lambda: new, now=clock.now, sleep=clock.sleep)
    run(r2, clock, 8)
    assert r2.state == "reading" and r2.table.origin == "discovered"
    assert r2.table.decks[0]["playhead"].text() == new.expected_chains()["playhead"][0]
    assert r2.readings()[0].title == "Bravo"


def test_reader_survives_rekordbox_quitting(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[0]); sim.play(0)
    clock.sleep(10)
    procs = [sim]
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: procs[0] if procs else None,
                        now=clock.now, sleep=clock.sleep)
    run(r, clock, 2)
    sim.closed = True
    # Windows may list the same process for a short time after alive() goes false.
    run(r, clock, 1)
    assert r.state == "waiting_for_rekordbox" and r.readings() == []
    assert r.detail == "start rekordbox"
    assert r.notes.count("detached: rekordbox closed") == 1

    replacement = SimRekordbox(build=2, clock=clock)
    procs[0] = replacement
    run(r, clock, 3)
    assert r.state == "reading" and r.table.origin == "cache"


def test_buffered_playhead_does_not_cause_a_relearn(tmp_path, tracks):
    """rekordbox moves the playhead once per audio buffer, so a 20 ms look often sees no
    movement and the next one a jump. Speed must come from a window, not one look."""
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock, buffer=2048)
    sim.load(0, tracks[0]); sim.set_pitch(0, 0.04); sim.play(0)
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r, clock, 4)
    assert r.state == "reading"
    table = r.table
    flips = 0
    was = None
    for _ in range(40 * 50):
        r.step()
        clock.sleep(0.02)
        d = r.readings()[0]
        flips += was is not None and d.playing != was
        was = d.playing
    assert r.table is table and r.state == "reading" and r.table.confirmed
    assert flips == 0 and was
    assert r._track[0].speed == pytest.approx(1.04, abs=0.01)
    sim.play(0, False)
    run(r, clock, 1)
    assert not r.readings()[0].playing


def test_a_deck_slot_that_aliases_another_is_ignored(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[0]); sim.play(0)
    sim.load(1, tracks[1])
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r, clock, 4)
    assert r.state == "reading" and len(r.table.decks) == 4
    sim.alias_slot(2, 0)
    run(r, clock, 2)
    decks = {d.deck: d for d in r.readings()}
    assert decks[1].loaded and decks[1].title == "Alpha"
    assert not decks[3].loaded
    assert any("deck 3 reads the same memory as deck 1" in n for n in r.notes)


def test_a_track_on_deck_4_alone_shows_as_deck_4(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(build=4, clock=clock)
    sim.load(3, tracks[2]); sim.play(3)
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    run(r, clock, 4)
    assert r.state == "reading"
    loaded = [d.deck for d in r.readings() if d.loaded]
    assert loaded == [4]
    assert r.readings()[3].title == "Charlie"


def test_bars_keep_counting_past_the_end_of_the_grid(tmp_path):
    f = tmp_path / "ANLZ0000.DAT"
    f.write_bytes(build_anlz([build_ppth("C:/Music/A - B.mp3"),
                              build_pqtz([(n % 4 + 1, 120.0, 0.5 * n) for n in range(8)])]))
    facts = TrackLibrary().get(str(f))
    beat, in_bar = facts.beat_at(3.5 + 0.5 * 5 + 0.25)      # 5.5 beats past the last one
    assert beat == pytest.approx(7 + 5.5) and in_bar == (3 + 5) % 4
    beats = [facts.beat_at(3.5 + 0.5 * k)[1] for k in range(8)]
    assert beats == [3, 0, 1, 2, 3, 0, 1, 2]


# ------------------------------------------------------------------ the music source
def test_music_source_is_opt_in_and_saved(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[2]); sim.play(0)
    clock.sleep(10)
    reader = RekordboxReader(tmp_path, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    src = RekordboxMusic(tmp_path, reader=reader)
    reader.step()
    assert not src.state().playing and src.describe()["enabled"] is False
    assert "Turn on" in src.describe()["status"]
    src.set_enabled(True)
    assert RekordboxMusic(tmp_path, reader=None).reader.enabled         # remembered
    run(reader, clock, 3)
    m = src.state()
    assert m.source == "rekordbox" and m.playing and m.track.title == "Charlie" and m.bpm == 140.0
    d = src.describe()
    assert d["connected"] and d["decks"][0]["title"] == "Charlie" and "rekordbox 7.9.2" in d["status"]


# ------------------------------------------------------------------ outputs
def test_osc_messages_follow_rkbx_link_layout(tmp_path, tracks):
    assert parse_osc(osc_message("/master/bpm/current", 128.5)) == ("/master/bpm/current", [128.5])
    assert parse_osc(osc_message("/0/track/title", "Alpha")) == ("/0/track/title", ["Alpha"])
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(1.0)
    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[0]); sim.play(0)
    clock.sleep(10)
    r = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    osc = OscOutput("127.0.0.1", rx.getsockname()[1])
    r.add_listener(osc)
    run(r, clock, 3)
    got = {}
    try:
        while True:
            a, args = parse_osc(rx.recv(2048))
            got[a] = args[0]
    except socket.timeout:
        pass
    rx.close(); osc.close()
    assert got["/master/bpm/current"] == pytest.approx(124.0)
    assert got["/0/track/title"] == "Alpha" and got["/master/track/artist"] == "DJ One"
    assert "/master/beat/trigger/1" in got and 0 <= got["/master/beat/subdiv/4"] < 1
    assert got["/master/phrase/current"] in ("Intro", "Verse 1", "Up 1", "Chorus", "Down", "Outro")


# ------------------------------------------------------------------ read-only
def test_reader_never_asks_for_write_access():
    assert memory.READ_ONLY_ACCESS & (0x20 | 0x08 | 0x02) == 0       # VM_WRITE, VM_OPERATION, CREATE_THREAD
    src = "\n".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.py") if p.name != "sim.py")
    for banned in ("WriteProcessMemory", "VirtualProtectEx", "CreateRemoteThread", "PROCESS_ALL_ACCESS",
                   "write_bytes(", "master.db"):
        assert banned not in src, banned
    assert not any(n.startswith("write") for n in dir(memory.WindowsProcess))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows memory API")
def test_windows_process_reads_itself():
    import ctypes
    buf = ctypes.create_string_buffer(b"beatwash-probe\x00")
    p = memory.WindowsProcess(os.getpid())
    try:
        assert memory.read_cstr(p, ctypes.addressof(buf)) == "beatwash-probe"
        assert p.module_base and p.module_size and p.exe_path.lower().endswith(".exe")
        assert p.alive() and any(r.image for r in p.regions())
    finally:
        p.close()


# ------------------------------------------------------------------ drives the real lights
@pytest.mark.parametrize("preview", [False, True])
def test_rekordbox_drives_the_lights_like_pro_dj_link(tmp_path, tracks, preview):
    """rekordbox is a full music source: with outputs on, the real DMX output carries the
    show it drives; Preview only darkens just the real outputs, as for any source."""
    from beatwash.controls import change_engine
    from beatwash.engine.core import LiveEngine
    from beatwash.fixtures import ProfileLibrary
    from beatwash.outputs import FakeOutput
    from beatwash.patch import Patch
    from beatwash.show import Show

    class CableOutput(FakeOutput):
        kind = "usb"

    clock = SimClock()
    sim = SimRekordbox(build=2, clock=clock)
    sim.load(0, tracks[1]); sim.play(0)
    clock.sleep(10)
    reader = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    src = RekordboxMusic(tmp_path, reader=reader)
    run(reader, clock, 3)
    eng = LiveEngine({"rekordbox": src}, seed=1)
    change_engine(eng, {"music": "rekordbox"})
    cable, screen = CableOutput(), FakeOutput()
    rig = Path(__file__).resolve().parent.parent / "shows" / "tmack-rig.json"
    show = Show(Patch.load(rig), ProfileLibrary(), [screen, cable])
    show.set_source(eng)
    show.preview_only = preview
    for _ in range(20):
        run(reader, clock, 0.05)
        show.tick()
    assert eng.active_music == "rekordbox" and eng.music.playing
    assert eng.music.track.title == "Bravo" and eng.music.bpm == 128.0
    assert any(screen.last[1])
    assert any(cable.last[1]) is (not preview)


def test_discovery_copes_with_a_full_browser_and_audio_counters(tmp_path, tracks):
    """Real rekordbox 7.2.20 had 1,637 track paths and 214 playhead-like counters in
    memory. Discovery must only pointer-scan the few that fit the playing track."""
    clock = SimClock()
    sim = SimRekordbox(build=3, clock=clock)
    browser = [write_track(tmp_path / "lib", f"Track {i}", "Someone", 120.0 + (i % 12)) for i in range(60)]
    sim.browse(browser)
    sim.add_counters(30)
    sim.load(0, tracks[0]); sim.load(1, tracks[1])
    sim.play(0)
    clock.sleep(15)
    d = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds())
    out = d.run()
    assert out.stage == "found", out.notes
    assert table_text(out.table) == expected_text(sim)
    assert any("have a matching tempo" in n for n in out.notes)


def test_discovery_rejects_four_copies_of_the_preview_clock(tracks):
    clock = SimClock(1010.0)
    sim = SimRekordbox(build=4, clock=clock)
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    sim.add_preview_clocks(tracks[0].bpm)

    idle = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds()).run()
    assert idle.stage == "waiting_for_play", idle.notes
    assert idle.table is None

    sim.play(0)
    clock.sleep(3.0)
    playing = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds()).run()
    assert playing.stage == "found", playing.notes
    assert playing.table.decks[0]["playhead"].text() == sim.expected_chains()["playhead"][0]


def test_reader_rejects_a_cached_preview_clock(tmp_path, tracks):
    sim = SimRekordbox(build=4, clock=SimClock(1010.0))
    sim.load(0, tracks[0])
    sim.add_preview_clocks(tracks[0].bpm)
    reader = RekordboxReader(tmp_path)
    reader.pm = sim
    table = OffsetTable(decks=[
        {"playhead": Chain((sim.root_preview, i * 8, sim.f_player), sim.f_playhead),
         "bpm": Chain((sim.root_preview, i * 8, sim.f_player), sim.f_bpm),
         "anlz_path": Chain.parse(sim.expected_chains()["anlz_path"][i])}
        for i in range(4)
    ])
    assert reader.check(table) == "bad"



# ------------------------------------------------------------------ poll recordings and replay
def replay_table(sim, master=True):
    chains = sim.expected_chains()
    decks = [{name: Chain.parse(chains[name][i]) for name in ("playhead", "bpm", "anlz_path")}
             for i in range(len(sim.decks))]
    return OffsetTable(decks=decks, master=Chain.parse(chains["master"][0]) if master else None)


class ReplayProcess(SimRekordbox):
    """Feed recorded raw readings through the same reader poll as a live process."""

    def __init__(self, clock, library):
        super().__init__(clock=clock)
        self.library = library
        self.tracks = {}
        self.paths = [0] * len(self.decks)

    def _sync(self):
        pass

    def load_poll(self, row):
        self.clock.t = row["t"]
        self._w(self.master_addr, bytes([row["raw_master"] if row["raw_master"] is not None else 255]))
        for deck in row["decks"]:
            i = deck["deck"] - 1
            track = deck["track"]
            if track and track not in self.tracks:
                path = f"replay/{track}/ANLZ0000.DAT"
                raw = path.encode("ascii") + b"\x00"
                ptr = self._alloc(len(raw) + 16)
                self._w(ptr, raw)
                self.tracks[track] = ptr
                summary = deck["grid"]
                if summary is not None:
                    n = summary["beats"]
                    grid = []
                    if n:
                        start, end = summary["first"], summary["last"]
                        span = (end - start) / max(n - 1, 1)
                        grid = [GridBeat((summary["first_beat_in_bar"] - 1 + j) % 4 + 1,
                                         summary["bpm"], start + span * j) for j in range(n)]
                        grid[-1].bpm = summary["last_bpm"]
                    self.library._cache[path] = TrackFacts(
                        path, grid=grid, phrases=[Phrase(**p) for p in summary["phrases"]])
            ptr = self.tracks[track] if track else 0
            if self.paths[i] != ptr:
                self._wp(self.path_holders[i] + self.f_path, ptr)
                self.paths[i] = ptr
            self._w(self.players[i] + self.f_playhead, struct.pack("<q", deck["playhead"] or 0))
            self._w(self.players[i] + self.f_bpm, struct.pack("<f", deck["bpm"] or 0.0))


def replay_recording(path, data_dir):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    reading = [row for row in rows if row["state"] == "reading" and row["decks"]]
    if not reading:
        return
    clock = SimClock(reading[0]["t"])
    library = TrackLibrary(check_files=False)
    sim = ReplayProcess(clock, library)
    reader = RekordboxReader(data_dir, enabled=True, now=clock.now, library=library)
    reader._attach(sim)
    table = replay_table(sim)
    table.sample_rate = reading[0]["sample_rate"]
    sim.load_poll(reading[0])
    if not any(row["raw_master"] is not None for row in reading):
        table.master = None
    reader._use(table, "replay")
    for row in reading:
        sim.load_poll(row)
        reader._poll()
        yield reader, row


def test_cli_poll_recording_excludes_personal_data(tmp_path, tracks, monkeypatch):
    clock = SimClock()
    sim = SimRekordbox(clock=clock)
    sim.load(0, tracks[0])
    sim.play(0)
    reader = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=clock.now, sleep=clock.sleep)
    reader._attach(sim)
    reader._use(replay_table(sim), "test table")
    monkeypatch.setattr(rekordbox_cli, "RekordboxReader", lambda *args, **kw: reader)
    monkeypatch.setattr(rekordbox_cli, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(rekordbox_cli, "time", SimpleNamespace(monotonic=clock.now, sleep=clock.sleep))

    output = tmp_path / "polls.jsonl"
    assert rekordbox_cli.main(["--record", str(output), "--seconds", "0.2"]) == 0
    result = output.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in result.splitlines()]
    assert len(rows) >= 10
    assert rekordbox_cli.main(["--record", str(output), "--seconds", "0.2"]) == 0
    assert output.read_text(encoding="utf-8").startswith(result)
    track = tracks[0]
    for private in (track.title, track.artist, str(track.anlz_dat), track.anlz_dat.name, "addr"):
        assert private not in result
    first = rows[0]["decks"][0]
    assert first["track"] == hashlib.sha256(str(track.anlz_dat).encode()).hexdigest()[:8]
    assert first["playhead"] == 0 and first["bpm"] == track.bpm
    assert first["grid"]["beats"] > 0 and first["grid"]["phrases"]
    assert first["grid"]["first"] < first["grid"]["last"]
    assert first["master"] and rows[0]["raw_master"] == 0


def test_replays_motion_track_changes_tail_and_master(tmp_path, tracks):
    clock = SimClock()
    sim = SimRekordbox(clock=clock, buffer=2048)
    sim.load(0, tracks[0])
    sim.play(0)
    reader = RekordboxReader(tmp_path, enabled=True, now=clock.now)
    reader._attach(sim)
    reader._use(replay_table(sim), "test table")
    capture = tmp_path / "mix.jsonl"
    phases = []
    with PollRecorder(capture, 50) as recorder:
        def record(phase, seconds):
            for _ in range(round(seconds * 50)):
                reader._poll()
                recorder.write(reader)
                phases.append(phase)
                clock.sleep(0.02)

        record("steady", 3)
        sim.set_pitch(0, 0.06)
        record("pitch", 3)
        sim.play(0, False)
        record("pause", 1)
        sim.play(0)
        record("resume", 2)
        sim.decks[0].position += 15
        record("seek", 2)
        sim.load(0, tracks[2])
        sim.play(0)
        record("change", 2)
        sim.load(1, tracks[1])
        sim.play(1)
        record("two decks", 2)
        sim.set_master(1)
        record("master", 2)
        sim.decks[1].position = tracks[1].seconds + 1
        sim.decks[1].since = clock.now()
        record("tail", 2)

    steady_phases = {"steady", "pitch", "resume", "seek", "change", "two decks", "master", "tail"}
    results = []
    for index, (replayed, row) in enumerate(replay_recording(capture, tmp_path / "replay")):
        phase = phases[index]
        results.append(replayed.readings())
        assert replayed.state == "reading"
        for actual, expected in zip(replayed.readings(), row["decks"]):
            assert actual.master == expected["master"]
            assert actual.playing == expected["playing"]
            assert actual.phrase == expected["phrase"]
            assert actual.bar_beat == pytest.approx(expected["bar_beat"], abs=0.003)
        if index >= 30 and phase in steady_phases and phases[index - 30] == phase:
            assert results[-1][0].playing
        if phase == "pitch" and phases[max(0, index - 80)] == phase:
            motion = replayed._track[0]
            assert motion.speed == pytest.approx(results[-1][0].bpm / results[-1][0].original_bpm, rel=0.01)

    assert len(results) == len(phases)
    assert not results[phases.index("resume") - 1][0].playing
    assert results[phases.index("change") - 1][0].seconds > 15
    assert results[phases.index("two decks") - 1][0].seconds < 3
    assert results[-1][1].master and results[-1][1].phrase == "outro"
    assert results[-1][1].beat > results[phases.index("tail")][1].beat



def test_cache_accepts_missing_optional_track_info(tmp_path, tracks):
    sim = SimRekordbox()
    sim.load(0, tracks[0])
    reader = RekordboxReader(tmp_path)
    reader.pm = sim
    table = replay_table(sim)
    table.decks[0]["track_info"] = Chain((sim.module_size + 8,), 0)
    assert reader.check(table) == "ok"


def test_empty_deck_ignores_stale_anlz_path_and_metadata(tmp_path, tracks):
    sim = SimRekordbox()
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    sim.decks[1].track = None  # a stale path remains in the slot, but BPM has reset to zero
    reader = RekordboxReader(tmp_path)
    reader._attach(sim)
    reader._use(replay_table(sim), "test table")
    reader._poll()
    first, second, *_ = reader.readings()
    assert first.loaded
    assert (second.loaded, second.anlz_path, second.title, second.original_bpm) == (False, "", "", 0.0)


def test_track_change_falls_back_to_new_file_name_when_metadata_pointer_breaks(tmp_path, tracks):
    sim = SimRekordbox()
    sim.load(0, tracks[0])
    reader = RekordboxReader(tmp_path, enabled=True, now=sim.clock.now)
    reader._attach(sim)
    reader._use(replay_table(sim), "test table")
    reader._poll()
    assert reader.readings()[0].title == tracks[0].title

    sim.load(0, tracks[1])
    run(reader, sim.clock, 0.55)
    assert reader.readings()[0].title == tracks[1].title


def test_path_discovery_prefers_numbered_deck_slot_to_library_history(tracks):
    sim = SimRekordbox()
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    exact = replay_table(sim)
    hint = replay_table(sim)
    hint.origin = "seed"
    for deck in hint.decks:
        original = deck["anlz_path"]
        deck["anlz_path"] = original.with_offset(0, original.root + 8)

    path = str(tracks[0].anlz_dat)
    # The same path string is reachable from a preview slot and the numbered deck slot.
    # Prefer the latter even when the former was ranked first for having more neighboring paths.
    numbered = exact.chain(0, "anlz_path")
    browse = numbered.with_offset(1, 0x38)
    discovery = Discovery(sim, TrackLibrary(), sim.clock.now, sim.clock.sleep, hints=[hint])
    found = discovery._assemble(exact.chain(0, "playhead"), exact.chain(0, "bpm"),
                                {path: [browse, numbered]}, discovery.library.get(path), 44100)
    assert found.chain(0, "anlz_path") == numbered


def test_needle_seek_keeps_a_paused_deck_paused(tmp_path):
    reader = RekordboxReader(tmp_path)
    motion = _DeckTrack()
    rate = 44100
    reader._motion(motion, rate * 20, 0, rate)
    reader._motion(motion, rate * 45, 0.02, rate)
    assert not motion.playing
    reader._motion(motion, rate * 45, 0.04, rate)
    assert not motion.playing
    reader._motion(motion, rate * 45 + 882, 0.06, rate)
    assert motion.playing



REAL_REKORDBOX_FIXTURES = Path(__file__).parent / "fixtures" / "rekordbox"


@pytest.mark.parametrize("name", [
    "steady", "two-decks-and-pause", "deck-4", "seek-resume-tempo-tail", "master-and-track-change",
])
def test_replay_rekordbox_7_2_20_on_device(tmp_path, name):
    rows = []
    speeds = []
    for reader, row in replay_recording(REAL_REKORDBOX_FIXTURES / f"{name}.jsonl", tmp_path):
        readings = {r.deck: r for r in reader.readings()}
        assert reader.state == "reading"  # a bad fit must not invalidate these traces
        if row["raw_master"] is not None:
            assert reader.master_reading().deck == row["raw_master"] + 1
        if row["t"] > 2 and reader._track[0].playing and reader._track[0].speed:
            speeds.append(reader._track[0].speed)
        rows.append((row["t"], readings))
    assert rows[-1][0] - rows[0][0] >= 30

    if name == "steady":
        assert all(decks[1].playing for t, decks in rows if t > 0.5)
        assert len(speeds) > 100
        assert sorted(speeds)[len(speeds) // 2] == pytest.approx(1, rel=0.01)
    elif name == "two-decks-and-pause":
        for t, decks in rows:
            if 1 < t < 27:
                assert decks[1].playing and decks[2].playing
                assert (round(decks[1].bpm), round(decks[2].bpm)) == (128, 120)
                assert decks[1].seconds - decks[2].seconds > 30
        assert not rows[-1][1][1].playing and rows[-1][1][2].playing
    elif name == "deck-4":
        assert all({d.deck for d in decks.values() if d.playing} == {4} for t, decks in rows if t > 0.5)
        assert all(d.loaded for d in rows[-1][1].values())
    elif name == "seek-resume-tempo-tail":
        paused = [decks[1] for t, decks in rows if 8.3 < t < 12.7]
        assert paused and all(not d.playing and 129 < d.seconds < 131 for d in paused)
        assert all(decks[1].playing for t, decks in rows if 13.4 < t < 25.9)
        assert all(decks[1].bpm == pytest.approx(120, abs=0.1) for t, decks in rows if 14 < t < 22)
        tail = [decks[1] for t, decks in rows if 25.5 < t < 26.15]
        assert tail[-1].beat > tail[0].beat > 366
        assert not rows[-1][1][1].playing
        assert rows[-1][1][4].bpm == pytest.approx(128, abs=0.1)
    else:
        assert rows[0][1][3].master and rows[-1][1][4].master
        assert rows[0][1][1].original_bpm == 120 and rows[-1][1][1].original_bpm == 128
        assert rows[0][1][1].anlz_path != rows[-1][1][1].anlz_path
        assert all(decks[3].playing and decks[4].playing for t, decks in rows if t > 0.6)


def test_ambiguous_counters_need_a_numbered_path(tracks):
    sim = SimRekordbox(clock=SimClock(1010.0))
    sim.load(0, tracks[0])
    sim.add_preview_clocks(tracks[0].bpm)
    expected = replay_table(sim)
    path = str(tracks[0].anlz_dat)
    library = TrackLibrary()
    discovery = Discovery(sim, library, sim.clock.now, sim.clock.sleep, hints=[expected])
    discovery._ambiguous_counters = True
    track = library.get(path)
    real = expected.chain(0, "anlz_path")
    browser = real.with_offset(1, 0x38)
    assert discovery._assemble(expected.chain(0, "playhead"), expected.chain(0, "bpm"),
                               {path: [browser]}, track, 44100) is None
    assert discovery._assemble(expected.chain(0, "playhead"), expected.chain(0, "bpm"),
                               {path: [browser, real]}, track, 44100).chain(0, "anlz_path") == real


def test_saved_table_survives_rekordbox_initializing(tmp_path, tracks, monkeypatch):
    sim = SimRekordbox()
    sim.load(0, tracks[0])
    exe = tmp_path / "rekordbox.exe"
    exe.write_bytes(b"simulated binary")
    sim.exe_path = str(exe)
    reader = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=sim.clock.now)
    reader._attach(sim)
    table = replay_table(sim)
    table.build = reader.build
    saved = reader.store.save(table)
    root = table.decks[0]["bpm"].root
    original = sim._read_ptr(sim.module_base + root)
    sim._wp(sim.module_base + root, 0)

    def unexpected_discovery(*args):
        pytest.fail("an initializing rekordbox must keep its saved table")

    monkeypatch.setattr(Discovery, "run", unexpected_discovery)
    run(reader, sim.clock, 5)
    assert reader.state == "waiting_for_rekordbox" and saved.is_file()

    sim._wp(sim.module_base + root, original)
    run(reader, sim.clock, 1)
    assert reader.state == "reading" and reader.table.origin == "cache"


def test_cached_master_waits_for_the_deck_manager(tmp_path, tracks):
    sim = SimRekordbox()
    sim.load(1, tracks[0])
    reader = RekordboxReader(tmp_path)
    reader._attach(sim)
    table = replay_table(sim)
    table.origin = "cache"
    root = table.master.root
    original = sim._read_ptr(sim.module_base + root)
    sim._wp(sim.module_base + root, 0)
    reader._use(table, "saved")

    assert table.master is not None
    reader._poll()
    assert reader.raw_master is None

    sim._wp(sim.module_base + root, original)
    sim.set_master(1)
    reader._poll()
    assert reader.raw_master == 1
    assert reader.master_reading().deck == 2


def test_copied_clocks_cannot_crowd_out_a_real_deck(tracks):
    clock = SimClock(1010.0)
    sim = SimRekordbox(clock=clock)
    sim.load(0, tracks[0])
    sim.load(1, tracks[1])
    sim.add_preview_clocks(tracks[0].bpm, extra=35)
    sim.play(0)
    clock.sleep(4)
    out = Discovery(sim, TrackLibrary(), clock.now, clock.sleep, hints=load_seeds()).run()
    assert out.stage == "found", out.notes
    assert out.table.decks[0]["playhead"].text() == sim.expected_chains()["playhead"][0]


# ------------------------------------------------------------------ the master deck chain
def master_reader(tmp_path, sim, chains):
    """A reader on ``sim`` with a saved table whose master chains are ``chains``."""
    reader = RekordboxReader(tmp_path, enabled=True, opener=lambda: sim, now=sim.clock.now,
                             sleep=sim.clock.sleep)
    reader._attach(sim)
    table = replay_table(sim)
    table.build = reader.build
    table.origin = "cache"
    table.set_master_chains([Chain.parse(c) for c in chains])
    reader._use(table, "saved")
    return reader, table


def poll_for(reader, clock, seconds, hz=50):
    for _ in range(int(seconds * hz)):
        reader._poll()
        clock.sleep(1.0 / hz)


def test_master_learner_keeps_every_chain_that_tracked_the_master(tmp_path, tracks):
    sim = SimRekordbox(build=3)
    sim.mirror_master = True
    sim.load(0, tracks[0]); sim.load(1, tracks[1])
    table = replay_table(sim, master=False)
    for i, d in enumerate(table.decks):
        d["track_info"] = Chain.parse(sim.expected_chains()["track_info"][i])
    learner = MasterLearner(MasterLearner.candidates_from(load_seeds(), table))
    for deck in (0, 1, 0, 1):
        sim.play(deck); sim.play(1 - deck, False); sim.set_master(deck)
        for _ in range(12):
            learner.observe(sim, [deck])
    e = sim.expected_chains()
    assert [c.text() for c in learner.ranked()] == [e["master"][0], e["master_mirror"][0]]
    table.set_master_chains(learner.ranked())
    store = OffsetStore(tmp_path)
    table.build = "b"
    store.save(table)
    back = store.load("b")
    assert [c.text() for c in back.master_chains()] == [e["master"][0], e["master_mirror"][0]]


def test_master_switch_between_two_playing_decks_survives_a_lost_chain(tmp_path, tracks):
    """After a restart the chain that worked last time reads nothing (Codex, Dec 2): the
    reader goes straight to a saved alternate, so a manual master switch while both decks
    play is still followed, and the alternate becomes the master chain."""
    sim = SimRekordbox(build=3)
    sim.mirror_master, sim.mirror_frozen = True, 255        # the old chain: no value any more
    e = sim.expected_chains()
    sim.load(2, tracks[0]); sim.load(3, tracks[1])
    sim.play(2); sim.play(3); sim.set_master(2)
    reader, table = master_reader(tmp_path, sim, [e["master_mirror"][0], e["master"][0]])
    poll_for(reader, sim.clock, 1)
    assert reader.master_reading().deck == 3 and reader.raw_master == 2
    sim.set_master(3)                                       # DJ presses MASTER on deck 4
    poll_for(reader, sim.clock, 0.2)
    assert reader.master_reading().deck == 4
    poll_for(reader, sim.clock, 6)
    assert table.master.text() == e["master"][0]
    assert reader.store.load(reader.build).master.text() == e["master"][0]
    assert any("master deck now read through" in n for n in reader.notes)


def test_master_chain_is_learned_again_when_it_stops_reading(tmp_path, tracks):
    sim = SimRekordbox(build=3)
    e = sim.expected_chains()
    sim.load(0, tracks[0]); sim.load(1, tracks[1])
    sim.play(0); sim.set_master(0)
    reader, table = master_reader(tmp_path, sim, [e["master"][0]])
    poll_for(reader, sim.clock, 1)
    assert reader.raw_master == 0
    holder = sim._read_ptr(sim.module_base + sim.root_master) + 0x20
    manager = sim._read_ptr(holder)
    sim._wp(manager + 0x278, 0)                              # the chain breaks
    poll_for(reader, sim.clock, 6)
    assert table.master is None and reader._master_learner is not None
    assert any("stopped reading" in n for n in reader.notes)
    assert reader.master_reading().deck == 1                # rule of thumb meanwhile
    sim._wp(manager + 0x278, sim.master_addr - 0x124)        # rekordbox fills it in again
    poll_for(reader, sim.clock, 7)
    assert table.master is not None and table.master.text() == e["master"][0]
    assert reader.store.load(reader.build).master.text() == e["master"][0]
    sim.play(1); sim.set_master(1)                           # now a switch with both playing
    poll_for(reader, sim.clock, 0.2)
    assert reader.master_reading().deck == 2


def test_a_stale_master_chain_that_contradicts_play_is_dropped(tmp_path, tracks):
    sim = SimRekordbox(build=3)
    sim.mirror_master, sim.mirror_frozen = True, 1          # stuck on deck 2
    e = sim.expected_chains()
    sim.load(0, tracks[0]); sim.load(1, tracks[1])
    sim.play(0); sim.set_master(0)
    reader, table = master_reader(tmp_path, sim, [e["master_mirror"][0]])
    poll_for(reader, sim.clock, 10)
    assert reader.master_reading().deck == 2                 # not long enough to judge
    poll_for(reader, sim.clock, 10)
    assert table.master is None
    assert any("while only deck 1 played" in n for n in reader.notes)
    assert reader.master_reading().deck == 1


def test_replayed_master_switch_with_two_decks_playing_and_a_lost_chain(tmp_path):
    """Codex's real 7.2.20 clip: decks 3 and 4 both play and the DJ moves master from 3 to
    4. Replayed with the first saved master chain reading nothing."""
    rows = []
    stale = None
    for reader, row in replay_recording(REAL_REKORDBOX_FIXTURES / "master-and-track-change.jsonl", tmp_path):
        sim = reader.pm
        if stale is None:
            stale = Chain.parse(sim.expected_chains()["master_mirror"][0])
            sim._w(sim.mirror_addr, bytes([255]))
            reader.table.set_master_chains([stale] + reader.table.master_chains())
            reader._poll()
        rows.append((row, reader.master_reading().deck))
    assert all(deck == row["raw_master"] + 1 for row, deck in rows)
    assert {deck for _, deck in rows} == {3, 4}
    assert reader.table.master != stale


def test_replayed_master_stays_put_when_the_chain_disappears(tmp_path):
    """The end of Codex's seek clip: the master chain stops reading while deck 4 plays.
    The last known master stays master."""
    last = None
    for reader, row in replay_recording(REAL_REKORDBOX_FIXTURES / "seek-resume-tempo-tail.jsonl", tmp_path):
        last = row, reader.master_reading()
    row, master = last
    assert row["raw_master"] is None and master is not None and master.deck == 4
