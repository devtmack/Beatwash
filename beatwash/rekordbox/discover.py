# SPDX-License-Identifier: GPL-3.0-or-later
"""Find the offset table for a rekordbox build Beatwash has never seen, with no help.

The DJ only has to use rekordbox normally: load a track and play it. Discovery then

1. finds the loaded tracks' ANLZ paths as strings in memory (rekordbox writes those files
   itself, so we know what they look like and can open them);
2. takes a few looks at memory while a deck plays and keeps the 8-byte counters that
   advance like a sample playhead (44.1 kHz times the pitch), steadily;
3. finds the tempo near that playhead or in an object it points to, and checks it against the beat grid
   (grid tempo times the speed the playhead moves at); this is the cross-check that
   rules out look-alikes;
4. walks pointers back from each value to a static address in rekordbox.exe (a pointer
   scan), keeping chains that still resolve live;
5. works out the per-deck layout from neighbouring array slots, matches the path array
   to the playhead array through the track that is actually playing, and adds the track
   info text and master deck when they can be identified.

Tables from earlier builds and from rkbx_wave's published 7.2.x offsets are used
as hints: a chain with the same shape as a known one is preferred.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .chains import Chain, PointerMap, Snapshot, reverse_scan
from .memory import MemoryReadError, ProcessMemory, read_cstr
from .offsets import OffsetTable
from .probe import BPM_RANGE, TEMPO_FORMATS, bpm_matches, plausible, read_field
from .tracks import TrackFacts, TrackLibrary, looks_like_anlz

log = logging.getLogger("beatwash.rekordbox")

RATES = (44100.0, 48000.0)
AUDIO_BUFFER = 2048              # samples: the most a playhead may lag between updates
TEMPO_TOL = 0.02                 # tempo vs grid x speed while learning (speed is measured
                                 # over ~1 s of a buffered playhead, so it is a little rough)
# where an absolute path starts: a drive letter, a UNC share, or a POSIX root
_PATH_START = re.compile(rb"(?:[A-Za-z]:[\\/]|\\\\|(?<![\x21-\x7e])/)")
MAX_DECKS = 4
MAX_HEADS = 24           # counters with a matching tempo that get a pointer scan
LOCAL_SPAN = 0x800
WIDE_SPAN = 0x1800
POINTER_SPAN = 0x100       # only follow links near the playhead, reading a small target prefix
MAX_PATHS = 32           # track paths that get a pointer scan
SCAN_NODES = 4000        # pointer-scan breadth per level (real rekordbox: ~7 M pointers)


@dataclass
class Outcome:
    table: Optional[OffsetTable] = None
    stage: str = "idle"          # waiting_for_track | waiting_for_play | failed | found
    detail: str = ""
    notes: List[str] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)


@dataclass
class _Playhead:
    addr: int
    rate: float                  # samples per second it moved at
    value: int


@dataclass
class _Tempo:
    addr: int
    encoding: str
    sample_rate: float
    matches: List[TrackFacts]
    expected: List[float]
    error: float
    bpm: float
    pointer: Optional[int] = None


class Discovery:
    def __init__(self, pm: ProcessMemory, library: TrackLibrary, now: Callable[[], float],
                 sleep: Callable[[float], None], hints: Sequence[OffsetTable] = (),
                 max_region: int = 256 << 20, look_gap: float = 0.6, capture: bool = False):
        self.pm, self.library, self.now, self.sleep = pm, library, now, sleep
        self.hints = list(hints)
        self.max_region = max_region
        self.look_gap = look_gap
        self.notes: List[str] = []
        self._ambiguous_counters = False
        self.capture = capture
        self.diagnostics: dict = {}
        self._tempo_encoding = "f32"

    def note(self, msg: str) -> None:
        self.notes.append(msg)
        log.info("discovery: %s", msg)

    # ------------------------------------------------------------------ run
    def run(self) -> Outcome:
        self._mirrored_only = self._ambiguous_counters = False
        self._tempo_encoding = "f32"
        self.diagnostics = {}

        def outcome(stage, detail, table=None):
            return Outcome(table=table, stage=stage, detail=detail, notes=self.notes,
                           diagnostics=self.diagnostics)

        snap = Snapshot(self.pm, max_region=self.max_region, clock=self.now)
        self.note(f"looked at {len(snap.regions)} memory regions, {snap.total_bytes / 1e6:.0f} MB")
        paths = self._find_paths(snap)
        if not paths:
            return outcome("waiting_for_track", "load a track in rekordbox")
        self.note(f"found {len(paths)} loaded track path(s) in memory")

        heads = self._find_playheads(snap)
        if self.capture:
            self.diagnostics["moving_playhead_candidates"] = len(heads)
        if not heads:
            return outcome("waiting_for_play", "no moving playhead detected. Play an analyzed track in rekordbox.")
        self.note(f"{len(heads)} value(s) move like a playhead")

        facts = [f for f in (self.library.get(p) for p in paths) if f and f.grid]
        if not facts:
            return outcome("waiting_for_track", "no beat grids found. Load an analyzed track in rekordbox.")

        pmap = PointerMap(snap)
        self.note(f"pointer map: {len(pmap)} pointers")
        deltas = self._hint_deltas()
        best = self._playhead_and_bpm(snap, pmap, heads, facts, deltas)
        if best is None:
            mirrored = self._mirrored_only
            best = self._playhead_and_bpm(snap, pmap, heads, facts, deltas, expanded=True)
            self._mirrored_only |= mirrored
        if best is None:
            if self._mirrored_only:
                return outcome("waiting_for_play", "only mirrored playheads detected. Play a track on a deck.")
            return outcome("failed", "motion detected, but deck playback is unconfirmed. "
                           "Checked nearby and linked f32, f64 and scaled integer tempos against beat grids. "
                           "Keep an analyzed track playing.")
        play_chain, bpm_chain, sample_rate, matches = best
        self.note(f"playhead {play_chain.text()}, tempo {bpm_chain.text()} "
                  f"({self._tempo_encoding}), {sample_rate:.0f} Hz")

        # only the tracks whose grid fits what's playing: rekordbox keeps paths for the
        # whole browser in memory, and pointer-scanning all of them takes far too long
        wanted = {f.anlz_path: paths[f.anlz_path] for f in matches if f.anlz_path in paths}
        path_chains = self._path_chains(pmap, dict(list(wanted.items())[:MAX_PATHS]))
        if not path_chains:
            return outcome("failed", "tempo matched a beat grid, but no deck track path was found")
        playing = next((f for f in matches if f.anlz_path in path_chains), matches[0])

        table = self._assemble(play_chain, bpm_chain, path_chains, playing, sample_rate,
                               unique_track=len([f for f in matches if f.anlz_path in path_chains]) == 1)
        if table is None:
            if self._ambiguous_counters:
                return outcome("waiting_for_play", "several moving counters fit the beat grids. "
                               "Play one analyzed track on a deck so Beatwash can identify it.")
            return outcome("failed", "tempo matched a beat grid, but the deck layout could not be confirmed")
        self._track_info(snap, pmap, table)
        table.master = self._master(table)
        table.origin, table.confirmed = "discovered", True
        return outcome("found", f"{len(table.decks)} deck(s)", table)

    # ------------------------------------------------------------------ step 1: paths
    def _find_paths(self, snap: Snapshot) -> Dict[str, List[int]]:
        out: Dict[str, List[int]] = {}
        for needle in (b"ANLZ0000.DAT\x00", b"ANLZ0000.dat\x00"):
            for hit in snap.find_bytes(needle):
                end = hit + len(needle) - 1
                start = snap.string_start(hit)
                raw = snap.bytes_at(start, end - start)
                if raw is None:
                    continue
                # heap neighbours can run into the string: start at the path's root
                m = list(_PATH_START.finditer(raw))
                if not m:
                    continue
                for cut in (m[-1].start(), m[0].start()):
                    text = raw[cut:].decode("utf-8", "replace")
                    if looks_like_anlz(text) and self.library.exists(text):
                        out.setdefault(text, []).append(start + cut)
                        break
        return out

    # ------------------------------------------------------------------ step 2: playheads
    def _find_playheads(self, snap: Snapshot) -> List[_Playhead]:
        addrs, v1 = snap.i64_in_range(4410, 48000 * 3 * 3600)
        if not len(addrs):
            return []
        t1 = self._times(snap, addrs)
        self.sleep(self.look_gap)
        v2, t2 = self._reread(addrs)
        self.sleep(self.look_gap)
        v3, t3 = self._reread(addrs)
        with np.errstate(divide="ignore", invalid="ignore"):
            r12 = (v2 - v1) / np.maximum(t2 - t1, 1e-6)
            r23 = (v3 - v2) / np.maximum(t3 - t2, 1e-6)
            r13 = (v3 - v1) / np.maximum(t3 - t1, 1e-6)
        lo, hi = RATES[0] * 0.45, RATES[1] * 1.6
        # rekordbox moves its playhead once per audio buffer, so each look can be up to a
        # buffer behind: allow that much jitter, and take the speed over both gaps
        jitter = 2 * AUDIO_BUFFER / max(self.look_gap, 0.05)
        ok = (r12 > lo) & (r12 < hi) & (np.abs(r23 - r12) <= np.maximum(r12 * 0.03, jitter))
        idx = np.nonzero(ok)[0][:256]
        return [_Playhead(int(addrs[i]), float(r13[i]), int(v3[i])) for i in idx]

    def _times(self, snap: Snapshot, addrs: np.ndarray) -> np.ndarray:
        starts = np.array([r.base for r in snap.regions], dtype=np.int64)
        times = np.array(snap.read_at, dtype=np.float64)
        k = np.searchsorted(starts, addrs, side="right") - 1
        return times[np.clip(k, 0, len(times) - 1)]

    def _reread(self, addrs: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Current values of many 8-byte slots, reading each region once."""
        vals = np.zeros(len(addrs), dtype=np.int64)
        times = np.zeros(len(addrs), dtype=np.float64)
        regions = sorted(self.pm.regions(), key=lambda r: r.base)
        starts = np.array([r.base for r in regions], dtype=np.int64)
        k = np.searchsorted(starts, addrs, side="right") - 1
        for ri in np.unique(k):
            if ri < 0:
                continue
            r = regions[int(ri)]
            sel = np.nonzero(k == ri)[0]
            try:
                data = self.pm.read(r.base, r.size)
            except MemoryReadError:
                continue
            t = self.now()
            arr = np.frombuffer(data, dtype="<i8", count=len(data) // 8)
            off = (addrs[sel] - r.base) // 8
            good = off < len(arr)
            vals[sel[good]] = arr[off[good]]
            times[sel] = t
        return vals, times

    # ------------------------------------------------------------------ step 3+4: tempo, chains
    def _playhead_and_bpm(self, snap: Snapshot, pmap: PointerMap, heads: List[_Playhead],
                          facts: List[TrackFacts], deltas: List[int], expanded: bool = False):
        """Pointer-scan moving counters only after their tempo agrees with a beat grid."""
        tempo_heads = []
        for h in heads:
            tempos = self._tempo_near(snap, h, facts, deltas, expanded)
            if tempos:
                tempo_heads.append((h, tempos))
        self._ambiguous_counters = len(tempo_heads) > MAX_HEADS
        scope = "in the wider or linked scan" if expanded else "nearby as f32"
        self.note(f"{len(tempo_heads)} of them have a matching tempo {scope}")
        if self.capture:
            self._capture_candidates(snap, heads, tempo_heads, expanded)
        if self._ambiguous_counters:
            # Several audio objects mirror the same sample clock. Remove exact copies
            # before the scan cap so they cannot crowd out the independent deck players.
            clocks = Counter(h.value for h, _ in tempo_heads)
            tempo_heads = [entry for entry in tempo_heads if clocks[entry[0].value] == 1]
        tempo_heads.sort(key=lambda item: self._tempo_rank(item[0], item[1][0], deltas, expanded))
        candidates, mirrored = [], set()
        for h, tempos in tempo_heads[:MAX_HEADS]:
            for chain in reverse_scan(pmap, h.addr, max_depth=4, max_nodes=SCAN_NODES)[:24]:
                if chain.resolve(self.pm) != h.addr:
                    continue
                struct_base = h.addr - chain.final
                for tempo in tempos:
                    anchor = tempo.addr if tempo.pointer is None else tempo.pointer
                    if not 0 <= anchor - struct_base < (0x3000 if expanded else 0x1000):
                        continue
                    if tempo.pointer is None:
                        bpm_chain = Chain(chain.derefs, tempo.addr - struct_base)
                    else:
                        target = self._pointer_target(snap, tempo.pointer)
                        bpm_chain = Chain((*chain.derefs, anchor - struct_base), tempo.addr - target)
                    if bpm_chain.resolve(self.pm) != tempo.addr:
                        continue
                    live = read_field(self.pm, bpm_chain, "bpm", tempo.encoding)
                    if not plausible("bpm", live) or not any(
                            bpm_matches(live, expected, TEMPO_TOL) for expected in tempo.expected):
                        continue
                    level, run, real = self._deck_run(chain, {"playhead": chain.final}, bpm_chain, tempo.encoding)
                    if real >= MAX_DECKS:
                        siblings = [(chain.with_offset(level, off), bpm_chain.with_offset(level, off)) for off in run]
                        copies = mirrored_playheads(self.pm, siblings, tempo.encoding)
                        if copies:
                            mirrored.update(copies)
                            continue
                    shape_rank = self._hint_rank(chain, "playhead")
                    tempo_rank = self._tempo_rank(h, tempo, deltas, expanded)
                    best_rank = (tempo_rank[0], shape_rank if self._ambiguous_counters else 0,
                                 -real, -min(len(run), MAX_DECKS), shape_rank, chain.cost(), tempo_rank[1:])
                    candidates.append((best_rank, chain, bpm_chain, tempo, h.addr))
        candidates = [c for c in candidates if c[-1] not in mirrored]
        if not candidates:
            self._mirrored_only = bool(mirrored)
            if tempo_heads:
                self.note("no grid-matched tempo resolved through a usable deck chain")
            return None
        _, chain, bpm_chain, tempo, _ = min(candidates, key=lambda c: c[0])
        self._tempo_encoding = tempo.encoding
        return chain, bpm_chain, tempo.sample_rate, tempo.matches

    @staticmethod
    def _tempo_rank(h: _Playhead, tempo: _Tempo, deltas: List[int], expanded: bool):
        anchor = tempo.addr if tempo.pointer is None else tempo.pointer
        delta = anchor - h.addr
        hinted = tempo.pointer is None and delta in deltas
        if not expanded:
            return not hinted, abs(h.rate / tempo.sample_rate - 1)
        return not hinted, tempo.error, tempo.pointer is not None, abs(delta)

    def _hint_deltas(self) -> List[int]:
        """Distance from playhead to tempo in known tables (0x70 in rekordbox 7.2)."""
        out = []
        for t in self.hints:
            for d in t.decks[:1]:
                if "bpm" in d and "playhead" in d and d["bpm"].derefs == d["playhead"].derefs:
                    out.append(d["bpm"].final - d["playhead"].final)
        return list(dict.fromkeys(out))

    @staticmethod
    def _window(snap: Snapshot, addr: int, before: int, after: int) -> Tuple[int, bytes]:
        index = snap.region_index(addr)
        if index < 0:
            return addr, b""
        base = snap.regions[index].base
        start = max(base, addr - before)
        end = addr + after
        return start, snap.buffers[index][start - base:end - base]

    @staticmethod
    def _pointer_target(snap: Snapshot, slot: int) -> int:
        return int.from_bytes(snap.bytes_at(slot, 8) or b"", "little")

    def _linked_windows(self, snap: Snapshot, addr: int):
        start, links = self._window(snap, addr, POINTER_SPAN, POINTER_SPAN)
        offsets = sorted(range(0, len(links) - 7, 8), key=lambda o: abs(start + o - addr))
        seen = set()
        for offset in offsets:
            slot = start + offset
            target = int.from_bytes(links[offset:offset + 8], "little")
            if target in seen or target % 4:
                continue
            seen.add(target)
            _, linked = self._window(snap, target, 0, POINTER_SPAN)
            if linked:
                yield target, linked, slot

    @staticmethod
    def _tempo_values(block: bytes, encoding: str):
        fmt, scale = TEMPO_FORMATS[encoding]
        # A double can start at either 4-byte slot. The two strided views also
        # handle values near the end of a short memory region.
        dtype = "<" + fmt
        size = np.dtype(dtype).itemsize
        for offset in range(0, size, 4):
            count = (len(block) - offset) // size
            if count <= 0:
                continue
            arr = np.frombuffer(block, dtype=dtype, count=count, offset=offset)
            with np.errstate(invalid="ignore"):
                idx = np.flatnonzero((arr >= BPM_RANGE[0] * scale) & (arr <= BPM_RANGE[1] * scale))
            for i in idx:
                yield int(i) * size + offset, float(arr[i]) / scale

    def _tempo_near(self, snap: Snapshot, h: _Playhead, facts: List[TrackFacts], deltas: List[int],
                    expanded: bool) -> List[_Tempo]:
        """Look for values consistent with grid tempo times measured playhead speed."""
        grids = []
        for sr in RATES:
            speed = h.rate / sr
            if not 0.45 < speed < 1.6:
                continue
            sec = h.value / sr
            grid = [(f, f.bpm_at(sec) * speed) for f in facts if sec <= f.seconds + 5]
            if grid:
                grids.append((sr, grid))
        if not grids:
            return []
        span = WIDE_SPAN if expanded else LOCAL_SPAN
        lo, block = self._window(snap, h.addr, span, span)
        blocks = [(lo, block, None)]
        if expanded:
            blocks.extend(self._linked_windows(snap, h.addr))

        tempos = []
        for base, raw, pointer in blocks:
            for encoding in TEMPO_FORMATS if expanded else ("f32",):
                for offset, bpm in self._tempo_values(raw, encoding):
                    addr = base + offset
                    for sr, grid in grids:
                        fits = [(f, expected) for f, expected in grid if bpm_matches(bpm, expected, TEMPO_TOL)]
                        if fits:
                            matches, expected = zip(*fits)
                            error = min(abs(bpm / value - 1) for value in expected)
                            tempos.append(_Tempo(addr, encoding, sr, list(matches), list(expected), error, bpm, pointer))
        if not expanded:
            # Preserve the original preference for 44.1 kHz, known distances and nearby values.
            return sorted(tempos, key=lambda t: (t.sample_rate, t.addr - h.addr not in deltas,
                                                abs(t.addr - h.addr)))[:1]
        return sorted(tempos, key=lambda t: self._tempo_rank(h, t, deltas, True))[:8]

    def _capture_candidates(self, snap: Snapshot, heads: List[_Playhead], tempo_heads, expanded: bool) -> None:
        """Keep numeric tempo-range values only, with offsets relative to each playhead."""
        matched = {h.addr: tempos for h, tempos in tempo_heads}
        ranked = sorted(heads, key=lambda h: (h.addr not in matched, min(abs(h.rate / sr - 1) for sr in RATES)))
        samples = []
        for h in ranked[:8]:
            start, block = self._window(snap, h.addr, WIDE_SPAN, WIDE_SPAN)
            values, linked_values = [], []
            for encoding in TEMPO_FORMATS:
                decoded = sorted(self._tempo_values(block, encoding), key=lambda v: abs(start + v[0] - h.addr))
                values.extend({"offset": start + offset - h.addr, "encoding": encoding, "bpm": bpm}
                              for offset, bpm in decoded[:16])
            for _, linked, pointer in self._linked_windows(snap, h.addr):
                for encoding in TEMPO_FORMATS:
                    linked_values.extend({"pointer_offset": pointer - h.addr, "offset": offset,
                                          "encoding": encoding, "bpm": bpm}
                                         for offset, bpm in self._tempo_values(linked, encoding))
                if len(linked_values) >= 32:
                    break
            samples.append({"address": hex(h.addr), "samples": h.value, "samples_per_second": h.rate,
                            "nearby_values": values, "linked_values": linked_values[:32], "grid_matches": [
                                {"offset": t.addr - (h.addr if t.pointer is None else self._pointer_target(snap, t.pointer)),
                                 "pointer_offset": None if t.pointer is None else t.pointer - h.addr,
                                 "encoding": t.encoding, "bpm": t.bpm, "sample_rate": t.sample_rate,
                                 "expected_bpm": t.expected[:8], "relative_error": t.error}
                                for t in matched.get(h.addr, [])
                            ]})
        self.diagnostics.update(scan="expanded" if expanded else "local_f32", candidates=samples)

    def _path_chains(self, pmap: PointerMap, paths: Dict[str, List[int]]) -> Dict[str, List[Chain]]:
        out: Dict[str, List[Chain]] = {}
        for text, addrs in paths.items():
            for a in addrs[:8]:
                for c in reverse_scan(pmap, a, max_depth=4, max_final=0x40, max_nodes=SCAN_NODES)[:24]:
                    addr = c.resolve(self.pm)
                    if addr is not None and read_field(self.pm, c, "anlz_path") == text:
                        out.setdefault(text, []).append(c)
        for text in out:
            ranked = []
            for c in set(out[text]):
                _, run, real = self._deck_run(c, {"anlz_path": c.final})
                ranked.append(((-real, -min(len(run), MAX_DECKS), self._hint_rank(c, "anlz_path"), c.cost()), c))
            out[text] = [c for _, c in sorted(ranked, key=lambda x: x[0])]
        return out

    def _hint_rank(self, chain: Chain, name: str) -> int:
        """0 when a known table has a chain of the same shape (inner offsets and final
        offset, roots aside), 1 for the same depth, 2 otherwise."""
        best = 2
        for t in self.hints:
            for d in t.decks:
                c = d.get(name)
                if c is None:
                    continue
                if c.depth == chain.depth and c.final == chain.final and c.derefs[2:] == chain.derefs[2:]:
                    return 0
                if c.depth == chain.depth:
                    best = 1
        return best

    # ------------------------------------------------------------------ step 5: decks
    def _deck_run(self, chain: Chain, fields: Dict[str, int], bpm: Optional[Chain] = None,
                  encoding: str = "f32") -> Tuple[int, List[int], int]:
        """(level, [offsets]) of the per-deck array: the deref level where neighbouring
        8-byte slots lead to the same kind of values (or to an empty slot). ``fields`` maps
        field names to final offsets to check on each sibling. The array with the most
        slots holding real values wins; empty slots only extend it, and it takes two decks
        with something loaded to see an array at all. Returns (level, offsets, loaded)."""
        best: Tuple[int, List[int], int] = (-1, [], 1)
        best_score = (1, 1)
        for level in range(1, chain.depth):
            o = chain.derefs[level]
            real, ok = set(), []
            first = next(iter(fields.values()))
            own_addr = Chain(chain.derefs, first).resolve(self.pm)
            for k in range(-MAX_DECKS + 1, MAX_DECKS):
                off = o + 8 * k
                if off < 0:
                    continue
                sib = chain.with_offset(level, off)
                if k != 0 and own_addr is not None and Chain(sib.derefs, first).resolve(self.pm) == own_addr:
                    continue        # another pointer to the same deck (an alias), not another deck
                chains = {n: Chain(sib.derefs, fo) for n, fo in fields.items()}
                if bpm is not None:
                    chains["bpm"] = bpm.with_offset(level, off)
                vals = [(n, read_field(self.pm, c, n, encoding), c) for n, c in chains.items()]
                if all(plausible(n, v) for n, v, _ in vals) and any(_filled(n, v) for n, v, _ in vals):
                    real.add(off)
                    ok.append(off)
                elif all((plausible(n, v) and not _filled(n, v)) or c.empty_slot(self.pm) for n, v, c in vals):
                    ok.append(off)
            run = _run_around(ok, o, 8)
            score = (len(real & set(run)), len(run))
            if score[0] >= 2 and score > best_score:
                best, best_score = (level, run, score[0]), score
        return best

    def _slot_base(self, chain: Chain, name: str, level: int) -> Optional[int]:
        """Offset of deck 1's slot at ``level`` in a known table with the same chain shape
        (0 for the playhead array, 8 for the path array in rekordbox 7.2: slot 0 there is
        the preview player)."""
        for t in self.hints:
            c = t.decks[0].get(name) if t.decks else None
            if c is not None and c.depth == chain.depth and level < c.depth:
                return c.derefs[level]
        return None

    def _assemble(self, play: Chain, bpm: Chain, paths: Dict[str, List[Chain]], playing: TrackFacts,
                  sample_rate: float, unique_track: bool = True) -> Optional[OffsetTable]:
        """Decks are numbered by array slot (deck 1 = the first slot), not by which slots
        happen to hold something, so deck numbers match rekordbox's."""
        level, base, _ = self._play_layout(play, bpm)
        if level >= 0:
            deck = (play.derefs[level] - base) // 8
            # The browser and preview players can have more populated paths than the actual
            # deck array. Prefer the path shape and slot of this deck from a known layout.
            hints = sorted(self.hints, key=lambda table: table.origin != "seed")
            for hint in hints:
                known = hint.chain(deck, "anlz_path")
                if known is None or hint.deck_numbers_assumed:
                    continue
                for chain in (c for candidates in paths.values() for c in candidates):
                    if chain.derefs[1:] == known.derefs[1:] and chain.final == known.final:
                        return self._build(play, bpm, chain, sample_rate, evidence=True)
        # When the tempo check matches more counters than we can cross-check, a
        # plausible library path alone is weak evidence. Wait for a numbered deck path.
        if self._ambiguous_counters:
            return None
        own = paths.get(playing.anlz_path) or []
        candidates = own + [c for t, cs in paths.items() if t != playing.anlz_path for c in cs]
        if not candidates:
            return None
        path_chain = candidates[0]
        if own:
            run_own = self._deck_run(own[0], {"anlz_path": own[0].final})[2]
            for c in candidates[len(own):len(own) + 4]:
                if self._deck_run(c, {"anlz_path": c.final})[2] > run_own:
                    path_chain = c
                    break
        evidence = unique_track and path_chain in own
        return self._build(play, bpm, path_chain, sample_rate, evidence)

    def _play_layout(self, play: Chain, bpm: Chain) -> Tuple[int, int, bool]:
        level, run, _ = self._deck_run(play, {"playhead": play.final}, bpm, self._tempo_encoding)
        assumed = level < 0
        if assumed:
            level = 1 if play.depth > 1 else -1
        if level < 0:
            return level, 0, assumed
        offset = play.derefs[level]
        base = self._slot_base(play, "playhead", level)
        if base is None or (offset - base) % 8 or not 0 <= (offset - base) // 8 < MAX_DECKS:
            base = min(run) if run else offset
        return level, base, assumed

    def _build(self, play: Chain, bpm: Chain, path: Chain, sample_rate: float, evidence: bool) -> OffsetTable:
        p_level, p_base, assumed = self._play_layout(play, bpm)
        if p_level < 0:
            return OffsetTable(decks=[{"playhead": play, "bpm": bpm, "anlz_path": path}],
                               sample_rate=sample_rate, deck_numbers_assumed=True, tempo_encoding=self._tempo_encoding)
        a_level, a_run, _ = self._deck_run(path, {"anlz_path": path.final})
        if a_level < 0:
            a_level = 1 if path.depth > 1 else -1
        p_off = play.derefs[p_level]
        playing_i = (p_off - p_base) // 8
        a_off = path.derefs[a_level] if a_level >= 0 else 0
        a_base = self._slot_base(path, "anlz_path", a_level) if a_level >= 0 else None
        if a_base is None or (a_off - a_base) % 8:
            a_base = min(a_run) if a_run else a_off
        if evidence and a_level >= 0:
            # the path of the track that is playing belongs to the playing deck
            a_base = a_off - 8 * playing_i
        decks = []
        for i in range(MAX_DECKS):
            pc = play.with_offset(p_level, p_base + 8 * i)
            deck = {"playhead": pc, "bpm": bpm.with_offset(p_level, p_base + 8 * i)}
            if a_level >= 0 and a_base + 8 * i >= 0:
                deck["anlz_path"] = path.with_offset(a_level, a_base + 8 * i)
            decks.append(deck)
        if assumed:
            self.note("only one deck loaded; deck numbers follow the known layout until a second deck loads")
        return OffsetTable(decks=decks, sample_rate=sample_rate, deck_numbers_assumed=assumed,
                           tempo_encoding=self._tempo_encoding)

    def extend(self, table: OffsetTable) -> bool:
        """A table learned while one deck was loaded can't see the per-deck array. Once a
        second deck is loaded it shows: confirm it (or rebuild on the level it is really
        at). No snapshot needed, so this is cheap enough to try every few seconds."""
        self._tempo_encoding = table.tempo_encoding
        loaded = [d for d in table.decks if read_field(self.pm, d.get("anlz_path"), "anlz_path")]
        playing = next((d for d in table.decks if (read_field(self.pm, d.get("bpm"), "bpm", self._tempo_encoding) or 0) > 0), None)
        if len(loaded) < 2 or playing is None:
            return False
        play, bpm = playing["playhead"], playing["bpm"]
        path = playing.get("anlz_path") or loaded[0]["anlz_path"]
        p_level, _, _ = self._deck_run(play, {"playhead": play.final}, bpm, self._tempo_encoding)
        if p_level < 0:
            return False
        ti = [d.get("track_info") for d in table.decks]
        if p_level == 1 and play.depth > 1:
            table.deck_numbers_assumed = False
        else:
            rebuilt = self._build(play, bpm, path, table.sample_rate, evidence=False)
            table.decks, table.deck_numbers_assumed = rebuilt.decks, False
            for d, t in zip(table.decks, ti):
                if t is not None:
                    d["track_info"] = t
        self.note(f"second deck seen; deck layout confirmed ({len(table.decks)} decks)")
        return True

    # ------------------------------------------------------------------ extras
    def _track_info(self, snap: Snapshot, pmap: PointerMap, table: OffsetTable) -> None:
        """rekordbox keeps "Title: x / Artist: y / Album: z" text per deck. Find it from the
        title in a loaded file's name, then place every deck on the same array. Optional:
        without it, titles come from the file name."""
        titles = {}
        for i, d in enumerate(table.decks):
            path = read_field(self.pm, d.get("anlz_path"), "anlz_path")
            facts = self.library.get(path) if path else None
            if facts and len(facts.title) >= 3:
                titles[i] = facts.title
        ranked = []
        for i, title in titles.items():
            for hit in snap.find_bytes((": " + title).encode("utf-8"))[:6]:
                # the text starts with a (translated) label; its true start is where a
                # pointer points, at most a short label before the title
                start = None
                for st in sorted({hit - off for _, off in pmap.pointing_into(hit, 48)}, reverse=True):
                    try:
                        if _track_info_like(read_cstr(self.pm, st, 200)):
                            start = st
                            break
                    except MemoryReadError:
                        continue
                if start is None:
                    continue
                for c in reverse_scan(pmap, start, max_depth=6, max_final=0x40, max_nodes=SCAN_NODES):
                    if c.resolve(self.pm) != start:
                        continue
                    level, run, real = self._deck_run(c, {"track_info": c.final})
                    ranked.append(((-real, self._hint_rank(c, "track_info"), c.cost()), c, level, run, i))
        if not ranked:
            return
        ranked.sort(key=lambda r: r[0])
        _, chain, level, run, deck_i = ranked[0]
        if level < 0:
            table.decks[deck_i]["track_info"] = chain
            return
        # which slot holds which deck: match titles, else keep the slot order
        slot_of = {}
        for off in run:
            text = read_field(self.pm, chain.with_offset(level, off), "track_info") or ""
            for i, title in titles.items():
                if ": " + title in text:
                    slot_of[i] = off
        anchor_i, anchor_off = deck_i, chain.derefs[level]
        for i in range(len(table.decks)):
            off = slot_of.get(i, anchor_off + 8 * (i - anchor_i))
            if off >= 0:
                table.decks[i]["track_info"] = chain.with_offset(level, off)
        self.note(f"track info text {table.decks[0].get('track_info').text() if table.decks[0].get('track_info') else '-'}")

    def _master(self, table: OffsetTable) -> Optional[Chain]:
        """Master deck index chains from the hints, kept only if they read a valid deck
        index now. Learning continues while the app runs (see MasterLearner)."""
        for t in self.hints:
            if t.master is not None:
                v = read_field(self.pm, t.master, "master")
                if v is not None and 0 <= v < len(table.decks):
                    return t.master
        return None


def mirrored_playheads(pm: ProcessMemory, pairs: Sequence[Tuple[Optional[Chain], Optional[Chain]]],
                       encoding: str = "f32") -> set[int]:
    """Four separate slots with one positive sample clock and tempo can be preview
    players advancing together even with the Performance decks empty."""
    by_reading: Dict[tuple, set[int]] = {}
    for play, bpm in pairs:
        if play is None:
            continue
        pos = read_field(pm, play, "playhead")
        tempo = read_field(pm, bpm, "bpm", encoding)
        addr = play.resolve(pm)
        if addr is not None and pos and pos > 0 and tempo and plausible("bpm", tempo):
            by_reading.setdefault((pos, tempo), set()).add(addr)
    return {addr for group in by_reading.values() if len(group) >= MAX_DECKS for addr in group}


def _filled(name: str, value) -> bool:
    """A slot with something loaded, as opposed to an empty deck."""
    return value not in (None, "", 0, 0.0)


def _run_around(offsets: List[int], center: int, stride: int) -> List[int]:
    s = set(offsets)
    if center not in s:
        return []
    lo = center
    while lo - stride in s:
        lo -= stride
    hi = center
    while hi + stride in s:
        hi += stride
    return list(range(lo, hi + stride, stride))


def _track_info_like(text: str) -> bool:
    lines = [l for l in text.splitlines() if l]
    return 2 <= len(lines) <= 6 and all(": " in l for l in lines[:2])


def parse_track_info(text: str) -> Tuple[str, str, str]:
    vals = [l.split(": ", 1)[1] if ": " in l else "" for l in text.splitlines()]
    vals += ["", "", ""]
    return vals[0], vals[1], vals[2]


class MasterLearner:
    """Learns where rekordbox keeps the master deck index while the app runs.

    Truth comes from play state: when exactly one deck is playing, rekordbox makes it the
    master. Candidates are byte offsets inside the structs the hint chains point at (and
    the deck-manager struct around them). A candidate is accepted once it has agreed on at
    least 20 looks covering two different master decks, and never disagreed more than 5 %.
    """

    def __init__(self, candidates: Sequence[Chain], known: Sequence[Chain] = ()):
        # ``known``: chains that worked for this build before (a saved master and its
        # alternates). They come back after fewer looks and a single master deck.
        self.known = set(known)
        candidates = list(dict.fromkeys(list(known) + list(candidates)))
        self.scores: Dict[Chain, List[int]] = {c: [0, 0] for c in candidates}
        self.seen: Dict[Chain, set] = {c: set() for c in candidates}

    @staticmethod
    def candidates_from(hints: Sequence[OffsetTable], table: OffsetTable) -> List[Chain]:
        out: List[Chain] = []
        roots = {c.root for d in table.decks for c in d.values()}
        for t in hints:
            m = t.master
            if m is None:
                continue
            out.append(m)
            ti = [d.get("track_info") for d in table.decks if d.get("track_info")]
            for r in roots | {c.root for c in ti}:
                moved = Chain((r, *m.derefs[1:]), m.final)
                out += [moved.with_offset(moved.depth, moved.final + k) for k in range(-0x40, 0x41)]
        return list(dict.fromkeys(out))

    def observe(self, pm: ProcessMemory, playing: List[int]) -> None:
        if len(playing) != 1:
            return
        truth = playing[0]
        for c, s in self.scores.items():
            v = read_field(pm, c, "master")
            if v is None:
                if c not in self.known:      # a known chain may just not be filled in yet
                    s[1] += 1
            elif v == truth:
                s[0] += 1
                self.seen[c].add(truth)
            else:
                s[1] += 1

    def _accepted(self, c: Chain) -> bool:
        good, bad = self.scores[c]
        if c in self.known:
            return good >= 10 and bad == 0
        return good >= 20 and len(self.seen[c]) >= 2 and bad <= 0.05 * (good + bad)

    def ranked(self) -> List[Chain]:
        """Every accepted chain, best first: most agreeing looks, then the cheapest chain."""
        ok = [c for c in self.scores if self._accepted(c)]
        return sorted(ok, key=lambda c: (-self.scores[c][0], c not in self.known, c.cost()[1]))

    def best(self) -> Optional[Chain]:
        ranked = self.ranked()
        return ranked[0] if ranked else None
