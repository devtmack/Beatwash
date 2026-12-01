# SPDX-License-Identifier: GPL-3.0-or-later
"""Pointer chains: how a value is found in rekordbox's memory, and how chains are found.

A chain is ``derefs`` plus ``final``. The first deref is relative to the start of the
rekordbox.exe module (a static global), so it survives restarts of the same build:

    addr = module_base
    for o in derefs: addr = *(addr + o)       # read a pointer
    value lives at addr + final

The text form ("05737C48 20 278 124": hex, the last number is ``final``) is the same
shape the open-source rkbx_wave project uses.

``PointerMap`` and ``reverse_scan`` do the discovery half: given the address of a value
we found by scanning, walk back through every pointer that leads to it until we reach a
static address inside the module. That is a classic pointer scan, done on a snapshot.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .memory import MemoryReadError, ProcessMemory, Region, read_u64

# The highest address a user-mode pointer can hold on 64-bit Windows.
USER_MAX = 0x7FFF_FFFF_FFFF


@dataclass(frozen=True)
class Chain:
    derefs: Tuple[int, ...]
    final: int

    @staticmethod
    def parse(text: str) -> "Chain":
        parts = [int(t, 16) for t in text.split()]
        if len(parts) < 2:
            raise ValueError(f"a chain needs a root and a final offset: {text!r}")
        return Chain(tuple(parts[:-1]), parts[-1])

    def text(self) -> str:
        return " ".join(f"{v:X}" for v in (*self.derefs, self.final))

    @property
    def root(self) -> int:
        return self.derefs[0]

    @property
    def depth(self) -> int:
        return len(self.derefs)

    def with_offset(self, level: int, value: int) -> "Chain":
        """level indexes derefs, or len(derefs) for the final offset."""
        if level == len(self.derefs):
            return Chain(self.derefs, value)
        d = list(self.derefs)
        d[level] = value
        return Chain(tuple(d), self.final)

    def offsets(self) -> List[int]:
        return [*self.derefs, self.final]

    def resolve(self, pm: ProcessMemory) -> Optional[int]:
        addr = pm.module_base
        try:
            for o in self.derefs:
                addr = read_u64(pm, addr + o)
                if addr <= 0x10000 or addr > USER_MAX:
                    return None
        except MemoryReadError:
            return None
        return addr + self.final

    def empty_slot(self, pm: ProcessMemory) -> bool:
        """True when every pointer up to the last one is valid and the last one is NULL:
        an empty deck slot (nothing loaded), not a broken chain."""
        addr = pm.module_base
        try:
            for i, o in enumerate(self.derefs):
                addr = read_u64(pm, addr + o)
                if addr == 0:
                    return i == len(self.derefs) - 1
                if addr <= 0x10000 or addr > USER_MAX:
                    return False
        except MemoryReadError:
            return False
        return False

    def cost(self) -> Tuple[int, int]:
        """Lower is a more believable chain: short, with small offsets."""
        return (self.depth, sum(self.derefs[1:]) + self.final)


# --------------------------------------------------------------------------- snapshots
class Snapshot:
    """A copy of the readable memory of a process at one moment.

    Holds region bytes so value scans and the pointer map can run with numpy. Big
    regions are skipped (audio buffers, waveform caches): rekordbox's deck state lives in
    small heap blocks and the module's data section.
    """

    def __init__(self, pm: ProcessMemory, max_region: int = 256 << 20, max_total: int = 4 << 30,
                 clock=None):
        self.module_base = pm.module_base
        self.module_size = pm.module_size
        self.regions: List[Region] = []
        self.buffers: List[bytes] = []
        self.read_at: List[float] = []
        total = 0
        for r in sorted(pm.regions(), key=lambda r: r.base):
            if r.size > max_region and not r.image:
                continue
            if total + r.size > max_total:
                break
            try:
                data = pm.read(r.base, r.size)
            except MemoryReadError:
                data = _read_patchy(pm, r)
            self.regions.append(r)
            self.buffers.append(data)
            self.read_at.append(clock() if clock else 0.0)
            total += len(data)
        self.total_bytes = total
        self._starts = [r.base for r in self.regions]

    def region_index(self, addr: int) -> int:
        i = bisect.bisect_right(self._starts, addr) - 1
        if i >= 0 and self.regions[i].contains(addr):
            return i
        return -1

    def bytes_at(self, addr: int, size: int) -> Optional[bytes]:
        i = self.region_index(addr)
        if i < 0:
            return None
        off = addr - self.regions[i].base
        b = self.buffers[i][off:off + size]
        return b if len(b) == size else None

    def is_static(self, addr: int) -> bool:
        return self.module_base <= addr < self.module_base + self.module_size

    # value scans ------------------------------------------------------------
    def find_bytes(self, needle: bytes) -> List[int]:
        hits = []
        for r, data in zip(self.regions, self.buffers):
            start = 0
            while True:
                i = data.find(needle, start)
                if i < 0:
                    break
                hits.append(r.base + i)
                start = i + 1
        return hits

    def string_start(self, addr: int, back: int = 520) -> int:
        """Walk back from addr to the byte after the previous NUL."""
        i = self.region_index(addr)
        if i < 0:
            return addr
        r, data = self.regions[i], self.buffers[i]
        off = addr - r.base
        lo = max(0, off - back)
        nul = data.rfind(b"\x00", lo, off)
        return r.base + (nul + 1 if nul >= 0 else lo)

    def i64_in_range(self, lo: int, hi: int) -> Tuple[np.ndarray, np.ndarray]:
        """(addresses, values) of 8-byte aligned i64 values in [lo, hi]."""
        addrs, vals = [], []
        for r, data in zip(self.regions, self.buffers):
            n = len(data) // 8
            if n == 0:
                continue
            arr = np.frombuffer(data, dtype="<i8", count=n)
            idx = np.nonzero((arr >= lo) & (arr <= hi))[0]
            if len(idx):
                addrs.append(r.base + idx.astype(np.int64) * 8)
                vals.append(arr[idx])
        if not addrs:
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        return np.concatenate(addrs), np.concatenate(vals)

    def f32_near(self, target: float, tol: float, lo_addr: int = 0, hi_addr: int = USER_MAX) -> List[int]:
        hits: List[int] = []
        with np.errstate(invalid="ignore", over="ignore"):
            for r, data in zip(self.regions, self.buffers):
                if r.end <= lo_addr or r.base >= hi_addr:
                    continue
                n = len(data) // 4
                arr = np.frombuffer(data, dtype="<f4", count=n)
                idx = np.nonzero(np.isfinite(arr) & (np.abs(arr - target) <= tol))[0]
                hits.extend(int(r.base + i * 4) for i in idx if lo_addr <= r.base + i * 4 < hi_addr)
        return hits

    def pointer_map(self) -> "PointerMap":
        return PointerMap(self)


def _read_patchy(pm: ProcessMemory, r: Region) -> bytes:
    out = bytearray(r.size)
    step = 1 << 16
    for off in range(0, r.size, step):
        n = min(step, r.size - off)
        try:
            out[off:off + n] = pm.read(r.base + off, n)
        except MemoryReadError:
            pass
    return bytes(out)


class PointerMap:
    """Every 8-byte aligned value in the snapshot that points into the snapshot, sorted by
    the value it points to, so "who points near X" is a binary search."""

    def __init__(self, snap: Snapshot, max_pointers: int = 60_000_000):
        self.snap = snap
        starts = np.array([r.base for r in snap.regions], dtype=np.uint64)
        ends = np.array([r.end for r in snap.regions], dtype=np.uint64)
        lo, hi = (starts.min(), ends.max()) if len(starts) else (0, 0)
        holders, values = [], []
        count = 0
        for r, data in zip(snap.regions, snap.buffers):
            n = len(data) // 8
            if n == 0:
                continue
            arr = np.frombuffer(data, dtype="<u8", count=n)
            idx = np.nonzero((arr >= lo) & (arr < hi))[0]
            if not len(idx):
                continue
            v = arr[idx]
            k = np.searchsorted(starts, v, side="right") - 1
            ok = (k >= 0) & (v < ends[np.clip(k, 0, len(ends) - 1)])
            idx, v = idx[ok], v[ok]
            holders.append(np.uint64(r.base) + idx.astype(np.uint64) * np.uint64(8))
            values.append(v)
            count += len(v)
            if count > max_pointers:
                break
        if holders:
            h, v = np.concatenate(holders), np.concatenate(values)
            order = np.argsort(v, kind="stable")
            self.values, self.holders = v[order], h[order]
        else:
            self.values = self.holders = np.zeros(0, np.uint64)

    def __len__(self) -> int:
        return len(self.values)

    def pointing_into(self, addr: int, max_offset: int) -> List[Tuple[int, int]]:
        """[(holder, offset)] for pointers p with addr - max_offset <= p <= addr."""
        lo = np.searchsorted(self.values, np.uint64(max(0, addr - max_offset)), side="left")
        hi = np.searchsorted(self.values, np.uint64(addr), side="right")
        return [(int(h), addr - int(v)) for h, v in zip(self.holders[lo:hi], self.values[lo:hi])]


def reverse_scan(pmap: PointerMap, target: int, max_depth: int = 5, max_offset: int = 0x800,
                 max_nodes: int = 20000, max_chains: int = 400, max_final: Optional[int] = None,
                 paths_per_node: int = 4) -> List[Chain]:
    """Chains from a static root in the module to ``target``, shortest first.

    ``max_final`` limits the last offset (a string is pointed at directly, give or take a
    small header; a big final offset there means two neighbouring heap blocks, which
    breaks as soon as rekordbox reallocates)."""
    snap = pmap.snap
    base = snap.module_base
    # node: (address that must be reached, path of offsets from that node to target)
    level: List[Tuple[int, Tuple[int, ...]]] = [(target, ())]
    seen: Dict[int, int] = {target: 1}     # node -> paths through it so far (a few allowed)
    found: List[Chain] = []
    for _depth in range(max_depth):
        nxt: List[Tuple[int, Tuple[int, ...]]] = []
        for addr, path in level:
            for holder, off in pmap.pointing_into(addr, max_offset):
                if path and off % 8:
                    continue                     # pointer members sit on 8-byte boundaries
                if not path and max_final is not None and off > max_final:
                    continue
                new_path = (off, *path)          # off is the offset added after reading at holder
                if snap.is_static(holder):
                    # holder = base + root; reading it gives p; p + new_path[0] ... -> target
                    found.append(Chain((holder - base, *new_path[:-1]), new_path[-1]))
                    if len(found) >= max_chains:
                        return sorted(set(found), key=Chain.cost)
                elif seen.get(holder, 0) < paths_per_node:
                    seen[holder] = seen.get(holder, 0) + 1
                    nxt.append((holder, new_path))
        if not nxt:
            break
        # keep the most promising nodes: small offsets first
        nxt.sort(key=lambda n: sum(n[1]))
        level = nxt[:max_nodes]
    return sorted(set(found), key=Chain.cost)


def deck_siblings(chain: Chain, stride: int = 8, span: int = 4) -> Dict[int, List[Chain]]:
    """For each deref level after the root: the chain with that level's offset moved by
    multiples of ``stride`` (per-deck arrays in rekordbox step by one pointer)."""
    out: Dict[int, List[Chain]] = {}
    for level in range(1, chain.depth):
        o = chain.derefs[level]
        out[level] = [chain.with_offset(level, o + k * stride) for k in range(-span + 1, span)
                      if o + k * stride >= 0]
    return out


def unique(chains: Iterable[Chain]) -> List[Chain]:
    return list(dict.fromkeys(chains))


def chains_text(chains: Sequence[Optional[Chain]]) -> List[Optional[str]]:
    return [c.text() if c else None for c in chains]
