"""The rekordbox desktop reader, against a synthetic rekordbox process.

The simulator lays memory out like a C++ app (static globals, per-deck heap objects,
decoys, pointer noise); "build 3" moves the globals and grows the player struct, which is
what a rekordbox update does to a reader.
"""

import os
import re
import socket
import sys
from pathlib import Path

import pytest

from beatwash.rekordbox import NOTICE
from beatwash.rekordbox import memory
from beatwash.rekordbox.chains import Chain, PointerMap, Snapshot, reverse_scan
from beatwash.rekordbox.discover import Discovery, MasterLearner, parse_track_info
from beatwash.rekordbox.offsets import OffsetStore, OffsetTable, load_seeds, parse_rkbx_wave, same_release
from beatwash.rekordbox.outputs import OscOutput, osc_message, parse_osc
from beatwash.rekordbox.reader import RekordboxReader
from beatwash.rekordbox.sim import SimClock, SimRekordbox, write_track
from beatwash.rekordbox.source import RekordboxMusic
from beatwash.rekordbox.tracks import TrackLibrary, title_artist
from beatwash.xdj.anlz import build_anlz, build_ppth, build_pqtz, read_grid, read_song_path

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
@pytest.mark.parametrize("build", [1, 3])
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
    procs.clear()
    run(r, clock, 1)
    assert r.state == "waiting_for_rekordbox" and r.readings() == []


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
