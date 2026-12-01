import struct

import pytest

from beatwash.engine.core import LiveEngine
from beatwash.engine.music import SimMusic
from beatwash.xdj.anlz import build_anlz, build_pssi, parse_pssi, read_structure, to_phrases
from beatwash.xdj.decks import Deck, DeckFollower, deck_to_music
from beatwash.xdj.link import MAGIC, rekordbox_reply
from beatwash.xdj.sim import XdjSim


@pytest.mark.parametrize("masked", [True, False])
def test_pssi_round_trip(masked):
    tag = build_pssi("high", 449, [(1, 1), (65, 2), (129, 5), (257, 6)], masked=masked)
    s = parse_pssi(tag)
    assert s.mood == "high" and s.end_beat == 449
    assert [(p.beat, p.kind) for p in s.phrases] == [(1, 1), (65, 2), (129, 5), (257, 6)]


def test_masked_tag_hides_mood():
    tag = build_pssi("low", 100, [(1, 1)], masked=True)
    assert struct.unpack(">H", tag[18:20])[0] > 20   # what makes the parser unmask


def test_high_mood_phrases_map_to_sections(tmp_path):
    f = tmp_path / "ANLZ0000.EXT"
    pssi = build_pssi("high", 449, [(1, 1), (65, 2), (129, 5), (257, 3), (289, 5), (385, 6)])
    f.write_bytes(build_anlz([b"PQT2" + struct.pack(">II", 12, 12), pssi]))
    phrases = to_phrases(read_structure(f))
    assert [(p.section, p.start_beat, p.beats) for p in phrases] == [
        ("intro", 0, 64), ("build", 64, 64), ("drop", 128, 128), ("break", 256, 32), ("drop", 288, 96), ("outro", 384, 64)]


def test_build_carved_before_mid_mood_chorus():
    s = parse_pssi(build_pssi("mid", 353, [(1, 1), (65, 2), (193, 9), (257, 10)], masked=True))
    phrases = to_phrases(s)
    assert [p.section for p in phrases] == ["intro", "groove", "build", "drop", "outro"]
    build = phrases[2]
    assert build.start_beat == 160 and build.beats == 32


def test_follower_stays_on_outgoing_deck_during_mix():
    f = DeckFollower()
    a = Deck(1, playing=True, on_air=True, master=True)
    b = Deck(2, playing=False)
    assert f.pick({1: a, 2: b}, now=0.0).player == 1
    b = Deck(2, playing=True, on_air=True, master=False)    # both up mid-mix: stay on deck 1
    assert f.pick({1: a, 2: b}, now=1.0).player == 1
    a = Deck(1, playing=True, on_air=False)                 # fader down on 1: hand over
    assert f.pick({1: a, 2: b}, now=2.0).player == 1        # (after riding out a flicker)
    assert f.pick({1: a, 2: b}, now=3.5).player == 2


def test_deck_to_music_countdown():
    s = parse_pssi(build_pssi("high", 449, [(1, 1), (65, 2), (129, 5)], masked=True))
    d = Deck(1, playing=True, on_air=True, bpm=128, beat=100.0, phrases=to_phrases(s))
    m = deck_to_music(d)
    assert m.section == "build" and m.beats_to_drop == pytest.approx(28)
    assert m.track.deck == "1"


def test_rekordbox_reply_packet():
    raw = rekordbox_reply(5)
    assert raw[:10] == MAGIC and raw[10] == 0x11 and len(raw) == 298
    assert raw[11:20] == b"rekordbox"


def test_sim_plays_mixes_and_hands_over(tmp_path):
    sim = XdjSim(tmp_path, t0=0.0)
    m = sim.state(now=1.0)
    assert m.playing and m.source == "xdj" and m.track.title == "Example Track A" and m.section == "intro"
    seen_titles, decks = set(), set()
    for t in range(0, 900, 2):
        m = sim.state(now=float(t))
        seen_titles.add(m.track.title)
        decks.add(m.track.deck)
    assert len(seen_titles) >= 2 and decks == {"1", "2"}


def test_engine_falls_back_when_link_drops(tmp_path):
    sim = XdjSim(tmp_path, t0=0.0, drop_link_every=100)
    eng = LiveEngine({"xdj": sim, "sim": SimMusic(t0=0.0)}, seed=1)
    eng.pick_music(10.0)
    assert eng.active_music == "xdj"
    eng.pick_music(90.0)                 # inside the simulated 20 s drop
    assert eng.active_music == "sim"


def test_link_answers_hello_and_reads_decks():
    from types import SimpleNamespace
    from beatwash.xdj.link import XdjLink

    sent = []
    clients = {1: SimpleNamespace(player_number=1, model="XDJ-XZ", play_state="playing", pitch=1.0, bpm=128.0,
                                  beat_count=33, on_air=True, state=["on_air", "master", "play"], track_id=0,
                                  loaded_slot="empty", loaded_player_number=1)}
    cl = SimpleNamespace(clients=list(clients.values()), getClient=lambda n: clients.get(n), eatBeat=lambda pkt: None)
    p = SimpleNamespace(cl=cl, status_sock=SimpleNamespace(sendto=lambda d, a: sent.append((d, a))),
                        handle_status_packet=lambda d, a: None)
    link = XdjLink()
    link._hook(p)
    p.handle_status_packet(MAGIC + bytes([0x10]) + b"XDJ-XZ".ljust(20, b"\0") + b"\x01\x01\x01\x00\x00", ("169.254.1.2", 50002))
    assert sent and sent[0][1] == ("169.254.1.2", 50002) and sent[0][0][10] == 0x11
    p.cl.eatBeat(SimpleNamespace(type="type_beat", player_number=1, content=SimpleNamespace(beat=1)))
    assert link._poll(p)
    m = link.state()
    assert m.playing and m.bpm == 128.0 and int(m.beat) == 32 and m.track.deck == "1"


def test_discovery_on_all_addresses(monkeypatch):
    """macOS and Linux: listen on every address and tell the cards apart by subnet."""
    import socket
    import threading
    import time

    from prodj.network import ip as prodj_ip
    from beatwash.xdj import link

    lo = ("lo", "127.0.0.2", "255.0.0.0", "00:00:00:00:00:00")
    monkeypatch.setattr(prodj_ip, "interfaces", lambda: [("en0", "192.168.77.5", "255.255.255.0", "aa"), lo])
    packet = MAGIC + bytes([0x06, 0x00]) + b"CDJ-3000".ljust(20, b"\0") + bytes(16)

    def send():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _ in range(10):
                s.sendto(packet, ("127.0.0.1", link.KEEPALIVE_PORT))
                time.sleep(0.1)

    threading.Thread(target=send, daemon=True).start()
    try:
        found = link._discover_wildcard(1.5)
    except OSError:
        pytest.skip("port 50000 is busy here")
    if found is None:
        pytest.skip("couldn't bind port 50000 here")
    assert found[0] == "lo" and found[-1] == ["CDJ-3000"]
