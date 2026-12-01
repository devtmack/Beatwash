# SPDX-License-Identifier: GPL-3.0-or-later
"""Pro DJ Link (XDJ-XZ, CDJ-2000NXS2, CDJ-3000, XDJ-1000MK2 and DJM mixers), built on
foursight's reader (same author, MIT).

What it does, per player on the network:
- finds the network card the players are on (USB "Pioneer DJ Network Adapter" or the
  LINK ethernet port) and joins as a virtual player on that card only, so rekordbox
  can run on the same laptop;
- answers the XDJ's "rekordbox hello" pings. Without an answer the XZ stops sending
  deck status after about a minute when rekordbox isn't running (found by the
  Pabst-DJ-Lighting project);
- follows beats, tempo, on-air and master flags for up to six players, and works out which
  deck is live (see ``decks.DeckFollower``);
- rides out link blips by coasting on the last deck for a few seconds, forgets a player
  that drops off (a reboot) and picks it up again when it comes back;
- fetches each loaded track's analysis file off the player's USB stick over NFS and
  reads rekordbox's phrases from it, plus title, artist and key from the stick's
  export database.
"""

from __future__ import annotations

import hashlib
import logging
import select
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..engine.music import MusicSource, MusicState, TrackInfo
from .anlz import read_structure, read_waveform, to_phrases
from ..engine.intensity import rate_intensity
from .decks import LINK_GRACE, Deck, DeckFollower, coast, deck_to_music

log = logging.getLogger(__name__)

_VENDOR = Path(__file__).resolve().parent / "vendor"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

KEEPALIVE_PORT = 50000
STATUS_PORT = 50002
MAGIC = b"Qspt1WmJOL"
VIRTUAL_PLAYER_NUMBER = 5     # the number we join as, unless a real player has it
PLAYER_NUMBERS = (1, 2, 3, 4, 5, 6)   # CDJ-3000s go up to 6; mixers are 33, rekordbox 17+
HELLO, REPLY = 0x10, 0x11


def cache_root() -> Path:
    from ..system import app_data_base
    d = app_data_base() / "beatwash" / "xdj_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def card_for(src: str, cards) -> Optional[tuple]:
    """The network card (iface, ip, mask, mac) on the same subnet as address ``src``."""
    from ipaddress import IPv4Address, IPv4Network
    for card in cards:
        if IPv4Address(src) in IPv4Network(f"{card[1]}/{card[2]}", strict=False):
            return card
    return None


def _discover_wildcard(timeout: float) -> Optional[Tuple[str, str, str, str, List[str]]]:
    """macOS and Linux: a socket bound to one card's address doesn't hear broadcasts there,
    so listen on all cards and tell them apart by the sender's subnet."""
    from prodj.network.ip import interfaces
    cards = interfaces()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    heard: Dict[tuple, set] = {}
    try:
        s.bind(("", KEEPALIVE_PORT))
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select([s], [], [], 0.5)
            if not ready:
                continue
            data, addr = s.recvfrom(2048)
            card = card_for(addr[0], cards)
            if data[:10] != MAGIC or card is None or addr[0] == card[1]:
                continue
            heard.setdefault(card, set()).add(data[0x0C:0x20].split(b"\0")[0].decode(errors="ignore"))
    except OSError:
        return None
    finally:
        s.close()
    if not heard:
        return None
    card = sorted(heard, key=lambda c: 0 if "pioneer" in c[0].lower() else 1)[0]
    return (*card, sorted(heard[card]))


def discover(timeout: float = 3.0) -> Optional[Tuple[str, str, str, str, List[str]]]:
    """Listen for Pro DJ Link keep-alives on every card. Returns (iface, ip, mask, mac, models)."""
    if sys.platform != "win32":
        return _discover_wildcard(timeout)
    from prodj.network.ip import interfaces
    socks = []
    for iface, ip, mask, mac in interfaces():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((ip, KEEPALIVE_PORT))
        except OSError:
            s.close()
            continue
        socks.append((iface, ip, mask, mac, s))
    if not socks:
        return None
    heard: Dict[str, set] = {}
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            ready, _, _ = select.select([x[-1] for x in socks], [], [], 0.5)
            for s in ready:
                data, addr = s.recvfrom(2048)
                if data[:10] != MAGIC or addr[0] == s.getsockname()[0]:
                    continue
                model = data[0x0C:0x20].split(b"\0")[0].decode(errors="ignore")
                heard.setdefault(s.getsockname()[0], set()).add(model)
    finally:
        for x in socks:
            x[-1].close()
    found = [x for x in socks if x[1] in heard]
    if not found:
        return None
    found.sort(key=lambda x: 0 if "pioneer" in x[0].lower() else 1)
    iface, ip, mask, mac, _ = found[0]
    return iface, ip, mask, mac, sorted(heard[ip])


def virtual_number(taken) -> int:
    """5 like rekordbox's own virtual player, or the first free number from 7 when a fifth
    player (a CDJ-3000 set) already uses it."""
    taken = set(taken)
    for n in (VIRTUAL_PLAYER_NUMBER, 7, 8, 9, 10, 11, 12, 13, 14, 15):
        if n not in taken:
            return n
    return VIRTUAL_PLAYER_NUMBER


def is_player(c) -> bool:
    """A real deck: not a mixer, not rekordbox, not a virtual CDJ like us."""
    model = str(getattr(c, "model", "") or "")
    return (getattr(c, "type", "") != "djm" and not model.upper().startswith("DJM")
            and model not in ("Virtual CDJ", "rekordbox") and 1 <= c.player_number <= 6)


def rekordbox_reply(player_number: int) -> bytes:
    from prodj.network import packets
    raw = packets.StatusPacket.build({
        "type": "rekordbox_reply", "model": "rekordbox", "u2": 1, "player_number": player_number,
        "extra": {"remaining_bytes": 0x104}, "content": {"name": "rekordbox"}})
    return raw.ljust(298, b"\x00")


class XdjLink(MusicSource):
    name = "xdj"

    def __init__(self, players: Tuple[int, ...] = PLAYER_NUMBERS, poll_hz: float = 60.0) -> None:
        self.players = players
        self.poll = 1.0 / poll_hz
        self.status = "Looking for DJ players on the LINK network…"
        self.connected = False
        self.decks: Dict[int, Deck] = {}
        self.follower = DeckFollower()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._beat_at: Dict[int, float] = {}
        self._own_beat: Dict[int, Tuple[int, float]] = {}   # player -> (beat number, time of that beat)
        self._bar_pos: Dict[int, int] = {}
        self._info: Dict[tuple, Tuple[TrackInfo, list]] = {}
        self._fetching: set = set()
        self._retry: Dict[tuple, float] = {}
        self._fetch_lock = threading.Lock()
        self.hello_replies = 0
        self.number = VIRTUAL_PLAYER_NUMBER
        self.models: Dict[int, str] = {}
        self.mixers: List[str] = []
        self._last: Optional[Tuple[Deck, float]] = None    # the followed deck and when we saw it

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="xdj", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def describe(self) -> dict:
        return {"name": self.name, "status": self.status, "connected": self.connected,
                "players": sorted(self.decks), "models": {str(k): v for k, v in sorted(self.models.items())},
                "mixers": self.mixers, "following": self.follower.current, "hello_replies": self.hello_replies}

    def state(self, now: Optional[float] = None) -> MusicState:
        t = time.monotonic()
        with self._lock:
            if self.connected:
                deck = self.follower.pick(self.decks, t)
                self._last = (deck, t) if deck is not None else None
                return deck_to_music(deck)
            if self._last and t - self._last[1] < LINK_GRACE:
                return deck_to_music(coast(self._last[0], t - self._last[1]))   # a blip: keep going
            return deck_to_music(None)

    # ------------------------------------------------------------------ main loop
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as e:
                log.exception("XDJ link crashed")
                self.status = f"XDJ link error: {e}. Retrying."
            self.connected = False
            self._stop.wait(2.0)

    def _session(self) -> None:
        from prodj.core.prodj import ProDj
        found = None
        while not self._stop.is_set() and not found:
            found = discover()
            if not found:
                self.status = "No DJ players found. Check the LINK cable or USB."
        if not found:
            return
        iface, ip, mask, mac, models = found
        self.status = f"Found {', '.join(models)} on {iface}"
        p = ProDj()
        # Windows: listen on the players' card only, so rekordbox can share the laptop. macOS and
        # Linux only deliver broadcasts to sockets on all addresses; we still send from ``ip``.
        p.keepalive_ip = p.beat_ip = p.status_ip = ip if sys.platform == "win32" else "0.0.0.0"
        p.own_ip = (iface, ip, mask, mac)
        p.cl.auto_request_beatgrid = False
        p.cl.log_played_tracks = False
        try:
            from prodj.data import pdbprovider
            pdbprovider.PDB_DOWNLOAD_DIR = str(cache_root() / "databases")
        except Exception:
            pass
        self._hook(p)
        p.start()
        self._stop.wait(1.5)                     # hear who's there before taking a number
        self.number = virtual_number(c.player_number for c in p.cl.clients)
        p.vcdj_set_player_number(self.number)
        p.vcdj_enable()
        last_seen = time.time()
        try:
            while not self._stop.is_set():
                if self._poll(p):
                    last_seen = time.time()
                elif time.time() - last_seen > 10:
                    self.status = "Lost the DJ players. Looking again…"
                    return
                time.sleep(self.poll)
        finally:
            try:
                p.stop()
            except Exception:
                pass

    def _hook(self, p) -> None:
        eat_beat = p.cl.eatBeat

        def beat_hook(packet):
            try:
                if packet.type == "type_beat":
                    pn = packet.player_number
                    now = time.time()
                    self._beat_at[pn] = now
                    self._bar_pos[pn] = int(packet.content.beat) - 1
                    c = p.cl.getClient(pn)
                    reported = int(getattr(c, "beat_count", 0) or 0) - 1 if c else -1
                    prev = self._own_beat.get(pn)
                    nxt = prev[0] + 1 if prev else reported
                    if reported >= 0 and abs(reported - nxt) > 2:
                        nxt = reported         # jumped (cue, loop, new track)
                    self._own_beat[pn] = (max(0, nxt), now)
            except Exception:
                pass
            eat_beat(packet)

        p.cl.eatBeat = beat_hook

        handle_status = p.handle_status_packet

        def status_hook(data, addr):
            try:
                if len(data) > 10 and data[:10] == MAGIC and data[10] == HELLO:
                    p.status_sock.sendto(rekordbox_reply(self.number), (addr[0], STATUS_PORT))
                    self.hello_replies += 1
            except Exception as e:
                log.warning("Could not answer rekordbox hello: %s", e)
            handle_status(data, addr)

        p.handle_status_packet = status_hook

    def _poll(self, p) -> bool:
        now = time.time()
        all_clients = list(p.cl.clients)
        clients = [c for c in all_clients if c.player_number in self.players and is_player(c)]
        self.mixers = sorted({str(c.model) for c in all_clients if not is_player(c) and
                              (getattr(c, "type", "") == "djm" or str(c.model).upper().startswith(("DJM", "XDJ")))})
        here = {c.player_number for c in clients}
        for pn in [pn for pn in self.models if pn not in here]:
            log.info("Player %d (%s) left the link", pn, self.models[pn])
            for table in (self.models, self._own_beat, self._bar_pos, self._beat_at):
                table.pop(pn, None)              # a rebooted player starts its beat count afresh
        if not clients:
            self.connected = False
            self.status = "Waiting for the players' decks…"
            return False
        decks: Dict[int, Deck] = {}
        for c in clients:
            pn = c.player_number
            playing = str(c.play_state) in ("playing", "looping")
            pitch = float(c.pitch) if isinstance(c.pitch, (int, float)) and c.pitch > 0 else 1.0
            bpm = float(c.bpm) * pitch if isinstance(c.bpm, (int, float)) and c.bpm < 1000 else 0.0
            own = self._own_beat.get(pn)
            if own:
                beat = own[0] + (min(0.999, (now - own[1]) * bpm / 60.0) if playing and bpm else 0.0)
            else:
                beat = float(max(0, int(c.beat_count or 1) - 1))
            self.models[pn] = str(c.model or "")
            d = Deck(player=pn, playing=playing, on_air=bool(c.on_air or "on_air" in c.state),
                     master="master" in c.state, bpm=bpm, beat=beat, beat_in_bar=self._bar_pos.get(pn, 0),
                     model=self.models[pn])
            if c.track_id and c.loaded_slot not in (None, "empty"):
                key = (c.loaded_player_number, c.loaded_slot, c.track_id, self._media_tag(p, c))
                d.track_key = key
                info = self._info.get(key)
                if info:
                    d.track, d.phrases = TrackInfo(**vars(info[0])), info[1]
                else:
                    self._ensure(p, key)
            decks[pn] = d
        with self._lock:
            self.decks = decks
            self.connected = True
        self.status = "Linked: " + ", ".join(f"deck {pn} ({self.models[pn] or 'player'})" for pn in sorted(decks))
        return True

    @staticmethod
    def _media_tag(p, c) -> str:
        src = p.cl.getClient(c.loaded_player_number)
        info = getattr(src, f"{c.loaded_slot}_info", None) if src is not None else None
        if not info:
            return "nomedia"
        ident = "|".join(str(info.get(k, "")) for k in ("name", "date", "bytes_total", "track_count"))
        return hashlib.sha1(ident.encode()).hexdigest()[:8]

    # ------------------------------------------------------------------ track analysis
    def _ensure(self, p, key) -> None:
        if key in self._fetching or time.time() < self._retry.get(key, 0):
            return
        self._fetching.add(key)
        threading.Thread(target=self._fetch, args=(p, key), name="xdj-fetch", daemon=True).start()

    def _fetch(self, p, key) -> None:
        src, slot, track_id, tag = key
        folder = cache_root() / "-".join(str(k) for k in key)
        try:
            with self._fetch_lock:
                db = p.data.pdb.get_db(src, slot)
                t = db.get_track(track_id)
                info = TrackInfo(track_id=str(track_id), title=t.title or "", artist=_safe(lambda: db.get_artist(t.artist_id).name),
                                 key=_safe(lambda: db.get_key(t.key_id).name),
                                 genre=_safe(lambda: db.get_genre(t.genre_id).name),
                                 bpm=(t.bpm_100 or 0) / 100.0)
                ext = folder / "ANLZ0000.EXT"
                if tag == "nomedia" or not ext.is_file():
                    folder.mkdir(parents=True, exist_ok=True)
                    player = p.cl.getClient(src)
                    if player is None:
                        raise RuntimeError(f"player {src} left the network")
                    base = t.analyze_path.rsplit("/", 1)[0]
                    part = folder / "ANLZ0000.EXT.part"
                    p.nfs.enqueue_download(player.ip_addr, slot, f"{base}/ANLZ0000.EXT", str(part), sync=True)
                    part.replace(ext)
            structure = read_structure(ext)
            phrases = to_phrases(structure) if structure else []
            if structure:
                info.mood = structure.mood
            rate_intensity(info, phrases, read_waveform(ext))
            self._info[key] = (info, phrases)
            log.info("Track %r: %d phrases", info.title, len(phrases))
        except Exception as e:
            log.warning("Could not load analysis for %s: %s", key, e)
            self._retry[key] = time.time() + 5
        finally:
            self._fetching.discard(key)


def _safe(fn) -> str:
    try:
        v = fn()
        return v or ""
    except Exception:
        return ""
