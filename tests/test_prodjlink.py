"""Pro DJ Link with two to four players and a mixer: which deck the lights follow through
mixes, previews, fader start and master handovers, and surviving reboots and link blips."""

from types import SimpleNamespace

import pytest

from beatwash.xdj.decks import LINK_GRACE, MASTER_HANDOVER, ON_AIR_GRACE, Deck, DeckFollower
from beatwash.xdj.link import XdjLink, is_player, virtual_number
from beatwash.xdj.sim import XdjSim


def follow(sim, until=1800.0, step=1.0):
    """[(time, deck followed or None, title)] over a stretch of the set."""
    out, t = [], 1.0
    while t < until:
        m = sim.state(now=t)
        out.append((t, m.track.deck if m.playing else None, m.track.title))
        t += step
    return out


def played(sim, until=1800.0):
    return sum(1 for start, _, _ in sim._schedule if start < until)


def switches(trace):
    return sum(1 for a, b in zip(trace, trace[1:]) if a[1] != b[1])


@pytest.mark.parametrize("players", [2, 3, 4])
def test_follows_every_deck_and_only_on_air_ones(tmp_path, players):
    sim = XdjSim(tmp_path, t0=0.0, players=players, preview=True)
    trace = follow(sim)
    assert {d for _, d, _ in trace} == {str(n) for n in range(1, players + 1)}
    for t, deck, _ in trace:
        # never the deck being previewed in headphones (a fader just pulled down gets ON_AIR_GRACE)
        was = sim.decks(t - ON_AIR_GRACE).get(int(deck))
        assert sim.decks(t)[int(deck)].on_air or (was and was.on_air), (t, deck)
    assert switches(trace) <= played(sim)     # one handover per mix, no flip-flopping


def test_fader_start_without_a_mixer_on_the_link(tmp_path):
    """No on-air flags at all: both decks count while they play, the lights stay on the
    outgoing one and move when fader start stops it."""
    sim = XdjSim(tmp_path, t0=0.0, players=2, mixer=False, fader_start=True)
    trace = follow(sim)
    assert all(d is not None for _, d, _ in trace)
    assert {d for _, d, _ in trace} == {"1", "2"}
    assert switches(trace) <= played(sim)


def test_master_handover_moves_the_lights(tmp_path):
    """No mixer and no fader start: the outgoing deck plays on to the end of its track, but
    once the DJ hands the tempo master to the new one the lights follow it."""
    sim = XdjSim(tmp_path, t0=0.0, players=2, mixer=False, master_late=True)
    trace = follow(sim, until=600.0, step=0.5)
    first = next(t for t, d, _ in trace if d == "2")
    start2 = sim._schedule[1][0]
    bpm2 = sim.tracks[sim._schedule[1][1]][1]
    handed = start2 + 40 * 60.0 / bpm2
    assert handed + MASTER_HANDOVER - 1 <= first <= handed + MASTER_HANDOVER + 1


def test_follower_rides_out_an_on_air_flicker_but_not_a_reboot():
    f = DeckFollower()
    a = Deck(1, playing=True, on_air=True, master=True)
    b = Deck(2, playing=True, on_air=True)
    assert f.pick({1: a, 2: b}, now=0.0).player == 1
    flicker = Deck(1, playing=True, on_air=False, master=True)
    assert f.pick({1: flicker, 2: b}, now=0.2).player == 1
    assert f.pick({1: a, 2: b}, now=0.4).player == 1
    assert f.pick({2: b}, now=0.5).player == 2           # deck 1 vanished: leave it at once


def test_player_reboot_mid_set(tmp_path):
    sim = XdjSim(tmp_path, t0=0.0, players=4, reboot=(1, 60.0, 30.0))
    for t in range(40, 140):
        m = sim.state(now=float(t))
        if 60 <= t < 90:
            assert m.track.deck != "1"               # gone while it reboots
    assert sim.state(now=95.0).playing


def test_short_link_blip_coasts_long_one_falls_back(tmp_path):
    sim = XdjSim(tmp_path, t0=0.0, blips=((100.0, 2.0), (200.0, 20.0)))
    before = sim.state(now=99.5)
    during = sim.state(now=101.0)
    assert during.playing and during.track.title == before.track.title
    assert during.beat == pytest.approx(before.beat + 1.5 * before.bpm / 60.0, abs=0.01)
    sim.state(now=199.5)
    assert sim.state(now=200.0 + LINK_GRACE + 1).playing is False
    assert sim.state(now=221.0).playing


def test_device_filter_and_virtual_number():
    dev = lambda n, model, kind="cdj": SimpleNamespace(player_number=n, model=model, type=kind)
    assert is_player(dev(1, "CDJ-3000")) and is_player(dev(6, "CDJ-3000")) and is_player(dev(2, "XDJ-1000MK2"))
    assert not is_player(dev(33, "DJM-900NXS2", "djm")) and not is_player(dev(33, "XDJ-XZ", "djm"))
    assert not is_player(dev(5, "Virtual CDJ")) and not is_player(dev(17, "rekordbox"))
    assert virtual_number([1, 2, 3, 4]) == 5
    assert virtual_number([1, 2, 3, 4, 5, 6]) == 7


def fake_link(clients):
    cl = SimpleNamespace(clients=clients, getClient=lambda n: next((c for c in clients if c.player_number == n), None),
                         eatBeat=lambda pkt: None)
    p = SimpleNamespace(cl=cl, status_sock=SimpleNamespace(sendto=lambda d, a: None), handle_status_packet=lambda d, a: None)
    link = XdjLink()
    link._hook(p)
    return link, p


def cdj(n, model="CDJ-3000", on_air=False, master=False, playing=True, beats=33):
    state = [x for x, on in (("on_air", on_air), ("master", master), ("play", playing)) if on]
    return SimpleNamespace(player_number=n, model=model, type="cdj", play_state="playing" if playing else "cued",
                           pitch=1.0, bpm=126.0, beat_count=beats, on_air=on_air, state=state, track_id=0,
                           loaded_slot="empty", loaded_player_number=n)


def test_link_with_four_cdjs_and_a_djm():
    clients = [cdj(1), cdj(2), cdj(3, on_air=True, master=True), cdj(4),
               SimpleNamespace(player_number=33, model="DJM-V10", type="djm")]
    link, p = fake_link(clients)
    assert link._poll(p)
    assert sorted(link.decks) == [1, 2, 3, 4] and link.mixers == ["DJM-V10"]
    m = link.state()
    assert m.playing and m.track.deck == "3"
    d = link.describe()
    assert d["models"]["3"] == "CDJ-3000" and d["following"] == 3


def test_link_forgets_a_rebooted_player_and_coasts_through_a_drop():
    clients = [cdj(1, on_air=True, master=True), cdj(2)]
    link, p = fake_link(clients)
    p.cl.eatBeat(SimpleNamespace(type="type_beat", player_number=2, content=SimpleNamespace(beat=1)))
    link._poll(p)
    assert 2 in link._own_beat
    p.cl.clients = [clients[0]]                       # player 2 reboots
    link._poll(p)
    assert 2 not in link._own_beat and 2 not in link.models
    m = link.state()
    link.connected = False                            # the whole link goes quiet for a moment
    blip = link.state()
    assert blip.playing and blip.track.deck == "1" and blip.beat >= m.beat
    link._last = (link._last[0], link._last[1] - LINK_GRACE - 1)
    assert not link.state().playing
