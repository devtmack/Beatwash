# SPDX-License-Identifier: GPL-3.0-or-later
"""A synthetic rekordbox process, for tests and for trying the reader without rekordbox.

It lays out memory the way a real C++ app does: a module image with static globals, heap
blocks holding per-deck objects reached through pointer chains, decoys (copies of values
nothing static points to, counters that tick at the wrong rate) and pointer-shaped noise.
``build`` changes where the globals live and, from build 3, grows the player struct so the
field offsets move, which is what a rekordbox update does to a reader.

It also writes matching ANLZ files (beat grid, song path, phrases) to a folder, so the
reader's cross-checks against the analysis files run for real.
"""

from __future__ import annotations

import random
import struct
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..xdj.anlz import build_anlz, build_ppth, build_pqtz, build_pssi
from .memory import MemoryReadError, Region

MODULE_BASE = 0x1_4000_0000
MODULE_SIZE = 0x40000
HEAP_BASE = 0x2_0000_0000
HEAP_BLOCK = 0x40000
HEAP_BLOCKS = 4


class SimClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def now(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += max(0.0, dt)


@dataclass
class SimTrack:
    title: str
    artist: str
    bpm: float
    seconds: float
    anlz_dat: Path


@dataclass
class SimDeck:
    track: Optional[SimTrack] = None
    playing: bool = False
    pitch: float = 0.0           # +0.02 = +2 %
    position: float = 0.0        # seconds at ``since``
    since: float = 0.0
    path_obj: int = 0            # heap address of the current path string


def write_track(folder: Path, title: str, artist: str, bpm: float, seconds: float = 240.0,
                rng: Optional[random.Random] = None) -> SimTrack:
    """ANLZ0000.DAT (+ .EXT) the way rekordbox desktop stores them."""
    rng = rng or random.Random(title)
    d = Path(folder) / "PIONEER" / "USBANLZ" / f"{rng.randrange(16**3):03x}" / str(uuid.UUID(int=rng.getrandbits(128)))
    d.mkdir(parents=True, exist_ok=True)
    beat_s = 60.0 / bpm
    beats = [((i % 4) + 1, bpm, 0.05 + i * beat_s) for i in range(int((seconds - 0.05) / beat_s))]
    song = f"C:/Users/dj/Music/{artist} - {title}.mp3"
    dat = d / "ANLZ0000.DAT"
    dat.write_bytes(build_anlz([build_ppth(song), build_pqtz(beats)]))
    n = len(beats)
    (d / "ANLZ0000.EXT").write_bytes(build_anlz([build_ppth(song), build_pssi(
        "high", n, [(1, 1), (65, 2), (129, 5), (min(n - 32, 257), 6)])]))
    return SimTrack(title, artist, bpm, seconds, dat)


class SimRekordbox:
    """Implements ``ProcessMemory`` over synthetic bytes. Reads only, like the real one;
    the simulator moves its own decks forward as the clock runs."""

    def __init__(self, build: int = 1, clock: Optional[SimClock] = None, decks: int = 4,
                 seed: int = 7, noise: float = 0.02, version: str = "", buffer: int = 0):
        self.build = build
        self.buffer = buffer        # >0: the playhead moves once per audio buffer, like the real one
        # a second copy of the master index 0xC bytes after the real one (a UI field). None
        # copies the master; a number freezes it there (a stale copy, or 255 = unset)
        self.mirror_master = False
        self.mirror_frozen: Optional[int] = None
        self.clock = clock or SimClock()
        self.rng = random.Random(seed * 1000 + build)
        self.pid = 4242
        self.module_base = MODULE_BASE
        self.module_size = MODULE_SIZE
        self.exe_path = ""
        self.version = version or f"7.9.{build}"
        self.closed = False
        self._mem: Dict[int, bytearray] = {MODULE_BASE: bytearray(MODULE_SIZE)}
        for i in range(HEAP_BLOCKS):
            self._mem[HEAP_BASE + i * HEAP_BLOCK * 2] = bytearray(HEAP_BLOCK)
        self._bases = sorted(self._mem)
        self._next = {b: 0x100 for b in self._bases if b != MODULE_BASE}
        self.decks = [SimDeck() for _ in range(decks)]
        self._counters: list = []
        self._preview_players: List[int] = []
        self.master = 0
        self._noise(noise)
        self._layout()

    # ------------------------------------------------------------------ memory plumbing
    def _region_of(self, addr: int):
        for b in self._bases:
            buf = self._mem[b]
            if b <= addr < b + len(buf):
                return b, buf
        return None, None

    def _w(self, addr: int, data: bytes) -> None:
        b, buf = self._region_of(addr)
        assert buf is not None and addr + len(data) <= b + len(buf), hex(addr)
        buf[addr - b:addr - b + len(data)] = data

    def _wp(self, addr: int, value: int) -> None:
        self._w(addr, struct.pack("<Q", value))

    def _alloc(self, size: int, align: int = 16) -> int:
        heaps = [b for b in self._bases if b != MODULE_BASE]
        for _ in range(len(heaps) * 2):
            b = self.rng.choice(heaps)
            off = (self._next[b] + self.rng.randrange(0, 0x400) + align - 1) // align * align
            if off + size < HEAP_BLOCK - 0x100:
                self._next[b] = off + size
                self._w(b + off - 16, bytes(size + 16))      # a heap block header, then the block
                return b + off
        raise MemoryError("sim heap full")

    def _noise(self, density: float) -> None:
        heaps = [b for b in self._bases if b != MODULE_BASE]
        for b, buf in self._mem.items():
            buf[:] = self.rng.randbytes(len(buf))
            # pointer-shaped noise: qwords pointing at random heap places
            for _ in range(int(len(buf) / 8 * density)):
                off = self.rng.randrange(0, len(buf) // 8) * 8
                target = self.rng.choice(heaps) + self.rng.randrange(0, HEAP_BLOCK // 8) * 8
                buf[off:off + 8] = struct.pack("<Q", target)
        # the module's static data holds real globals only (set in _layout), not noise
        data_start = 0x20000
        self._mem[MODULE_BASE][data_start:] = bytes(MODULE_SIZE - data_start)
        code = self._mem[MODULE_BASE]
        for off in range(0, data_start, 8):            # code bytes never look like heap pointers
            if HEAP_BASE <= struct.unpack_from("<Q", code, off)[0] < HEAP_BASE + HEAP_BLOCK * 2 * HEAP_BLOCKS:
                code[off:off + 8] = bytes(8)

    # ------------------------------------------------------------------ layout
    def _layout(self) -> None:
        r = self.rng
        grow = 0x10 if self.build >= 3 else 0
        self.f_bpm = 0x1A0 + grow
        self.f_playhead = 0x130 + grow
        self.f_player = 0x2B0 if self.build < 6 else 0x2D8
        self.f_path = 0x3F0
        n = len(self.decks)
        slots = list(range(0x20000, MODULE_SIZE - 0x100, 8))
        r.shuffle(slots)
        self.root_decks, self.root_paths, self.root_master = slots[:3]
        # deck array: root -> array of deck objects (stride 8), deck -> +0x2B0 -> player
        arr = self._alloc(8 * n)
        self._wp(MODULE_BASE + self.root_decks, arr)
        self.players = []
        self._deck_objs = []
        for i in range(n):
            deck_obj = self._alloc(0x300)
            player = self._alloc(0x200 + grow)
            self._wp(arr + 8 * i, deck_obj)
            self._wp(deck_obj + self.f_player, player)
            self.players.append(player)
            self._deck_objs.append(deck_obj)
        # path holders: root -> array whose slot 0 is the preview player (empty), decks from 8
        parr = self._alloc(8 * (n + 1))
        self._wp(MODULE_BASE + self.root_paths, parr)
        self.path_holders = []
        for i in range(n):
            holder = self._alloc(0x400)
            self._wp(parr + 8 * (i + 1), holder)
            self.path_holders.append(holder)
        # deck manager: root -> +0x20 -> manager. Master index: manager +0x278 -> byte at
        # +0x124. Track info text: manager +0x410 -> array (+0x80 per deck) -> +0x168 -> +0xF0
        m1, m2, m3 = self._alloc(0x40), self._alloc(0x500), self._alloc(0x200)
        self._wp(MODULE_BASE + self.root_master, m1)
        self._wp(m1 + 0x20, m2)
        self._wp(m2 + 0x278, m3)
        self.master_addr = m3 + 0x124
        self.mirror_addr = m3 + 0x130
        tarr = self._alloc(0x80 + 8 * n)
        self._wp(m2 + 0x410, tarr)
        self.info_holders = []
        for i in range(n):
            t, u = self._alloc(0x200), self._alloc(0x100)
            self._wp(tarr + 0x80 + 8 * i, t)
            self._wp(t + 0x168, u)
            self.info_holders.append(u)
        # decoys: a UI object that points at the selected deck's object (a real, stable
        # chain to one deck's values, but not through the deck array)
        ui = self._alloc(0x40)
        self._wp(MODULE_BASE + slots[3], ui)
        self._wp(ui + 0x18, self._deck_objs[1])
        self.root_ui, self.root_preview = slots[3:5]
        self.decoy_ms = self._alloc(64)               # a millisecond counter (wrong rate)
        self.decoy_copy = self._alloc(64)             # a stale copy of deck 1's playhead
        self.history = self._alloc(0x1000)            # recently-loaded paths, unreachable
        self._history_at = 0
        self._sync()

    def expected_chains(self) -> Dict[str, List[str]]:
        n = len(self.decks)
        hx = lambda *v: " ".join(f"{x:X}" for x in v)
        return {
            "bpm": [hx(self.root_decks, 8 * i, self.f_player, self.f_bpm) for i in range(n)],
            "playhead": [hx(self.root_decks, 8 * i, self.f_player, self.f_playhead) for i in range(n)],
            "anlz_path": [hx(self.root_paths, 8 * (i + 1), self.f_path, 0) for i in range(n)],
            "track_info": [hx(self.root_master, 0x20, 0x410, 0x80 + 8 * i, 0x168, 0xF0, 0) for i in range(n)],
            "master": [hx(self.root_master, 0x20, 0x278, 0x124)],
            "master_mirror": [hx(self.root_master, 0x20, 0x278, 0x130)],
        }

    # ------------------------------------------------------------------ decks (the "DJ")
    def load(self, deck: int, track: SimTrack) -> None:
        d = self.decks[deck]
        d.track, d.playing, d.position, d.since = track, False, 0.0, self.clock.now()
        raw = str(track.anlz_dat).encode("utf-8") + b"\x00"
        obj = self._alloc(len(raw) + 16)               # a fresh string, like std::string
        self._w(obj, raw)
        d.path_obj = obj
        self._wp(self.path_holders[deck] + self.f_path, obj)
        info = f"Title: {track.title}\nArtist: {track.artist}\nAlbum: \x00".encode("utf-8")
        iobj = self._alloc(len(info) + 16)
        self._w(iobj, info)
        self._wp(self.info_holders[deck] + 0xF0, iobj)
        if self._history_at + len(raw) < 0x1000:      # rekordbox keeps copies elsewhere
            self._w(self.history + self._history_at, raw)
            self._history_at += len(raw) + 8
        self._sync()

    def alias_slot(self, slot: int, deck: int) -> None:
        """Point deck array slot ``slot`` at deck ``deck``'s object: two slots, one player."""
        arr = self._read_ptr(MODULE_BASE + self.root_decks)
        self._wp(arr + 8 * slot, self._deck_objs[deck])

    def _read_ptr(self, addr: int) -> int:
        b, buf = self._region_of(addr)
        return struct.unpack("<Q", bytes(buf[addr - b:addr - b + 8]))[0]

    def browse(self, tracks: List[SimTrack]) -> None:
        """rekordbox's browser keeps a path string for every track in view: lots of real,
        existing ANLZ paths that no deck has loaded."""
        for t in tracks:
            raw = str(t.anlz_dat).encode("utf-8") + b"\x00"
            self._w(self._alloc(len(raw) + 16), raw)

    def add_counters(self, n: int = 20) -> None:
        """Audio-engine style counters: they advance at a sample rate but have no tempo
        beside them."""
        for _ in range(n):
            self._counters.append((self._alloc(32), self.rng.choice((44100, 48000)), self.rng.randrange(1, 10**7)))
        self._sync()

    def add_preview_clocks(self, bpm: float, extra: int = 0) -> None:
        """Independent player objects that all expose the same running audio clock."""
        arr = self._alloc(8 * len(self.decks))
        self._wp(MODULE_BASE + self.root_preview, arr)
        self._preview_bpm = bpm
        for i in range(len(self.decks)):
            deck, player = self._alloc(0x300), self._alloc(0x200 + 0x10)
            self._wp(arr + 8 * i, deck)
            self._wp(deck + self.f_player, player)
            self._preview_players.append(player)
        self._preview_players.extend(self._alloc(0x200 + 0x10) for _ in range(extra))
        self._sync()

    def play(self, deck: int, playing: bool = True) -> None:
        d = self.decks[deck]
        d.position = self._pos(d)
        d.since = self.clock.now()
        d.playing = playing
        self._sync()

    def set_pitch(self, deck: int, pitch: float) -> None:
        d = self.decks[deck]
        d.position, d.since, d.pitch = self._pos(d), self.clock.now(), pitch
        self._sync()

    def set_master(self, deck: int) -> None:
        self.master = deck
        self._sync()

    def _pos(self, d: SimDeck) -> float:
        if not d.playing:
            return d.position
        return d.position + (self.clock.now() - d.since) * (1 + d.pitch)

    def _sync(self) -> None:
        t = self.clock.now()
        for i, d in enumerate(self.decks):
            p = self.players[i]
            bpm = d.track.bpm * (1 + d.pitch) if d.track else 0.0
            self._w(p + self.f_bpm, struct.pack("<f", bpm))
            pos = int(self._pos(d) * 44100)
            if self.buffer:
                pos -= pos % self.buffer
            self._w(p + self.f_playhead, struct.pack("<q", pos))
        for player in self._preview_players:
            self._w(player + self.f_playhead, struct.pack("<q", int((t % 100) * 44100)))
            self._w(player + self.f_bpm, struct.pack("<f", self._preview_bpm))
        for addr, rate, start in getattr(self, "_counters", []):
            self._w(addr, struct.pack("<q", start + int(t * rate)))
        d0 = self.decks[0]
        self._w(self.decoy_ms, struct.pack("<q", int(t * 1000)))
        self._w(self.decoy_copy, struct.pack("<q", int(int(self._pos(d0)) * 44100)))  # whole seconds only
        self._w(self.master_addr, bytes([self.master]))
        if self.mirror_master:
            self._w(self.mirror_addr, bytes([self.master if self.mirror_frozen is None else self.mirror_frozen]))

    # ------------------------------------------------------------------ ProcessMemory
    def read(self, addr: int, size: int) -> bytes:
        if self.closed:
            raise MemoryReadError("process gone")
        b, buf = self._region_of(addr)
        if buf is None or addr + size > b + len(buf):
            raise MemoryReadError(f"0x{addr:X}")
        self._sync()
        return bytes(buf[addr - b:addr - b + size])

    def regions(self) -> List[Region]:
        return [Region(b, len(self._mem[b]), image=(b == MODULE_BASE)) for b in self._bases]

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        pass
