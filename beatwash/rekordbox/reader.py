# SPDX-License-Identifier: GPL-3.0-or-later
"""The rekordbox desktop reader: live deck state from rekordbox's memory, kept working
across rekordbox updates.

Off unless the user turns it on (Settings). When on, it:

1. waits for rekordbox.exe and opens it read-only;
2. picks the offset table: the one cached for this exact build, else a published one for
   the same release (rkbx_link/rkbx_wave 7.2.x, checked live), else it learns a new one
   while the DJ plays (see ``discover``);
3. reads every deck at ``poll_hz``: tempo, playhead, loaded track (ANLZ path and track
   info text), master deck; works out beat, bar position and phrase from the ANLZ files;
4. keeps checking itself: a deck's tempo must equal its beat grid's tempo times the speed
   the playhead moves. Agreement confirms and caches the table; lasting disagreement or
   broken pointers throw it away and start learning again.

Nothing here writes to rekordbox, its memory, its files or its database.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..engine.music import Phrase, TrackInfo
from .chains import Chain
from .discover import Discovery, MasterLearner, mirrored_playheads, parse_track_info
from .memory import ProcessMemory, open_rekordbox
from .offsets import DECK_FIELDS, OffsetStore, OffsetTable, build_id, exe_version, load_seeds, same_release
from .probe import bpm_matches, plausible, read_field
from .tracks import TrackFacts, TrackLibrary

log = logging.getLogger("beatwash.rekordbox")

NOTICE = ("Reads rekordbox's memory and analysis files on this computer to follow your decks. "
          "Read-only: it never changes rekordbox, its files or its library. rekordbox has no "
          "official API for this and its licence limits reverse engineering, so it's off "
          "unless you turn it on, and you use it at your own risk.")

CONFIRM_LOOKS = 25        # agreeing looks (tempo = grid x speed) to confirm a table
DOUBT_S = 10.0            # tempo disagreeing with the grid this long, without a break: relearn
CACHE_STARTUP_S = 15.0   # wait for rekordbox to initialize its globals before dropping a saved table
MASTER_LOST_S = 5.0       # master chain unreadable (or naming an empty deck) this long while
                          # a deck plays: try the next saved chain, then learn it again
MASTER_WRONG_S = 15.0     # one deck playing alone, the chain naming a stopped deck this long:
                          # the chain is wrong (rekordbox hands master to the deck that plays)
SOLO_S = 3.0              # a deck counts as "playing alone" after this long
BROKEN_S = 8.0            # every chain broken this long: relearn
SPEED_WINDOW_S = 0.25     # playback speed is measured over at least this long
SPEED_FIT_S = 1.0         # ... and at most this long
STILL_S = 0.3             # playhead unchanged this long: the deck stopped


@dataclass
class DeckReading:
    deck: int                        # 1-based, as rekordbox shows it
    loaded: bool = False
    anlz_path: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    bpm: float = 0.0                 # tempo as playing
    original_bpm: float = 0.0        # the beat grid's tempo here
    seconds: float = 0.0
    beat: float = 0.0                # 0-based beat in the track, fractional
    beat_in_bar: int = 0             # 0..3
    playing: bool = False
    master: bool = False
    phrase: str = ""
    next_phrase: str = ""
    beats_to_next: Optional[float] = None
    phrases: List[Phrase] = field(default_factory=list)
    raw_playhead: Optional[int] = field(default=None, repr=False, compare=False)
    raw_bpm: Optional[float] = field(default=None, repr=False, compare=False)

    @property
    def bar_beat(self) -> float:
        """Position in the bar, 0..4 (rkbx_link's "beat")."""
        return self.beat_in_bar + (self.beat % 1.0)

    def to_dict(self) -> dict:
        d = asdict(self)
        for key in ("phrases", "raw_playhead", "raw_bpm"):
            d.pop(key)
        return d


@dataclass
class _DeckTrack:
    """Playback speed from the playhead. rekordbox moves the playhead once per audio
    buffer, so one 20 ms look often sees no movement and the next a jump. Speed is a line
    fitted through the moments the playhead changed over the last second: at a change the
    value is fresh, so only the poll timing adds error, and the fit averages that out."""
    last_pos: Optional[int] = None
    last_t: float = 0.0
    changes: List[tuple] = field(default_factory=list)    # (time, position) at each change
    moved_t: float = -1e9
    speed: float = 0.0
    speed_t: float = -1e9            # when speed was last measured
    playing: bool = False


class RekordboxReader:
    def __init__(self, data_dir: Path, enabled: bool = False,
                 opener: Callable[[], Optional[ProcessMemory]] = open_rekordbox,
                 now: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 library: Optional[TrackLibrary] = None, poll_hz: float = 50.0, max_decks: int = 4,
                 capture_discovery: bool = False):
        self.store = OffsetStore(Path(data_dir) / "offsets")
        self.enabled = enabled
        self.opener, self.now, self.sleep = opener, now, sleep
        self.library = library or TrackLibrary()
        self.poll_hz = poll_hz
        self.max_decks = max_decks
        self.pm: Optional[ProcessMemory] = None
        self.table: Optional[OffsetTable] = None
        self.version = self.build = ""
        self.state = "off" if not enabled else "waiting_for_rekordbox"
        self.detail = ""
        self.notes: List[str] = []
        self.capture_discovery = capture_discovery
        self.discovery_report: dict = {}
        self._decks: List[DeckReading] = []
        self._track: Dict[int, _DeckTrack] = {}
        self._agree = 0
        self._doubt_since: Optional[float] = None
        self._doubt_last = 0.0
        self._aliased: Dict[int, int] = {}       # deck index -> earlier deck it duplicates
        self._broken_since: Optional[float] = None
        self._next_try = 0.0
        self._learn_wait = 5.0
        self._cache_startup_until = 0.0
        self._cache_retry_at = 0.0
        self._tick = 0
        self._master_learner: Optional[MasterLearner] = None
        self._sticky_master: Optional[int] = None
        self.raw_master: Optional[int] = None
        self._master_lost_since: Dict[Chain, float] = {}
        self._master_wrong_since: Optional[float] = None
        self._solo: Optional[tuple] = None        # (deck index, since) while one deck plays alone
        self._listeners: List[Callable[["RekordboxReader"], None]] = []
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ control
    def set_enabled(self, on: bool) -> None:
        self.enabled = bool(on)
        if not on:
            self._detach("off")
        elif self.state == "off":
            self.state = "waiting_for_rekordbox"

    def add_listener(self, fn: Callable[["RekordboxReader"], None]) -> None:
        self._listeners.append(fn)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="rekordbox-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        self._detach("off" if not self.enabled else "stopped")

    def _run(self) -> None:
        period = 1.0 / self.poll_hz
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.step()
            except Exception:                    # never take the app down
                log.exception("rekordbox reader step failed")
                self._detach("waiting_for_rekordbox")
                self._stop.wait(3.0)
            wait = period if self.state == "reading" else 0.5
            self._stop.wait(max(0.0, wait - (time.monotonic() - t0)))

    # ------------------------------------------------------------------ one step
    def step(self) -> None:
        if not self.enabled:
            self.state = "off"
            return
        now = self.now()
        if self.pm is None:
            if now < self._next_try:
                return
            self._next_try = now + 3.0
            pm = self.opener()
            if pm is None:
                self.state, self.detail = "waiting_for_rekordbox", "start rekordbox"
                return
            self._attach(pm)
        if not self.pm.alive():
            self._detach("waiting_for_rekordbox", "rekordbox closed")
            return
        if self.table is None:
            self._choose_table()
            if self.table is None:
                return
        self._poll()

    def _attach(self, pm: ProcessMemory) -> None:
        self.pm = pm
        self.discovery_report = {}
        self.version = getattr(pm, "version", "") or exe_version(pm.exe_path)
        self.build = build_id(pm.exe_path, self.version) if pm.exe_path else f"{self.version or 'unknown'}-sim"
        self.table, self._decks, self._track = None, [], {}
        self._learn_wait, self._next_learn = 5.0, 0.0
        self._cache_startup_until = self.now() + CACHE_STARTUP_S if pm.exe_path else 0.0
        self._cache_retry_at = 0.0
        log.info("rekordbox %s attached (build %s)", self.version or "?", self.build)

    def _detach(self, state: str, why: str = "") -> None:
        if why:
            log.info("rekordbox reader: detached (%s)", why)
            self.notes.append(f"detached: {why}")
        if self.pm is not None:
            try:
                self.pm.close()
            except Exception:
                pass
        self.pm, self.table = None, None
        with self._lock:
            self._decks = []
        self.state, self.detail = state, ""
        if why == "rekordbox closed":
            # The Windows process can still appear in the process list while it exits.
            self._next_try = self.now() + 3.0
            self.detail = "start rekordbox"

    # ------------------------------------------------------------------ choosing a table
    def check(self, table: OffsetTable) -> str:
        """'bad' (a chain reads nonsense), 'ok' (a loaded track's path reads back and
        exists), or 'unknown' (nothing loaded yet, nothing wrong)."""
        good = 0
        for d in table.decks:
            for name in DECK_FIELDS:
                chain = d.get(name)
                if chain is None:
                    continue
                v = read_field(self.pm, chain, name, table.tempo_encoding)
                if v is None:
                    if not chain.empty_slot(self.pm):
                        return "bad"
                    continue
                if not plausible(name, v):
                    return "bad"
                if name == "anlz_path" and v:
                    if not self.library.exists(v):
                        return "bad"
                    good += 1
        if mirrored_playheads(self.pm, [(d.get("playhead"), d.get("bpm")) for d in table.decks],
                              table.tempo_encoding):
            return "bad"
        return "ok" if good else "unknown"

    def _choose_table(self) -> None:
        now = self.now()
        if now < self._cache_retry_at:
            return
        cached = self.store.load(self.build)
        if cached is not None:
            verdict = self.check(cached)
            if verdict != "bad":
                return self._use(cached, f"saved table for this build ({verdict})")
            if now < self._cache_startup_until:
                self.state, self.detail = "waiting_for_rekordbox", "waiting for rekordbox to initialize its decks"
                self._cache_retry_at = now + 0.5
                return
            self.notes.append("the saved table no longer reads right; learning again")
            self.store.forget(self.build)
        for seed in load_seeds():
            if self.version and same_release(seed.version, self.version):
                if self.check(seed) == "ok":
                    seed.build = self.build
                    return self._use(seed, f"published offsets for {seed.version}")
        if now < getattr(self, "_next_learn", 0.0):
            return
        self.state = "learning"
        out = Discovery(self.pm, self.library, self.now, self.sleep, hints=self.store.hints(self.version),
                        capture=self.capture_discovery).run()
        # Keep the last moving sample if the DJ pauses before ending the report.
        if out.diagnostics.get("candidates") or not self.discovery_report.get("candidates"):
            self.discovery_report = out.diagnostics
        self.detail = out.detail
        self.notes = (self.notes + out.notes[-20:])[-100:]
        if out.table is None:
            self._next_learn = self.now() + self._learn_wait
            self._learn_wait = min(60.0, self._learn_wait * 1.5)
            if out.stage == "failed":
                self.detail = f"still learning: {out.detail}"
            return
        out.table.version, out.table.build = self.version, self.build
        self.store.save(out.table)
        self._use(out.table, "learned for this build")

    def _use(self, table: OffsetTable, why: str) -> None:
        table.decks = table.decks[:self.max_decks]
        self.table = table
        self.state, self.detail = "reading", why
        self._agree = 0
        self._doubt_since = None
        self._aliased = {}
        self._track = {}
        self._broken_since = None
        self._master_learner = None
        self._master_lost_since = {}
        self._master_wrong_since = None
        self._solo = None
        if not any(plausible("master", read_field(self.pm, c, "master")) for c in table.master_chains()):
            # a saved chain may only be missing while rekordbox starts up: keep it, and
            # learn on the side in case it never comes back
            if table.origin != "cache":
                table.set_master_chains([])
            self._start_master_learner()
        log.info("rekordbox reader: %s (%s)", why, table.origin)

    def _relearn(self, why: str) -> None:
        log.warning("rekordbox reader: %s; learning again", why)
        self.notes.append(why)
        if self.table is not None and self.table.origin != "seed":
            self.store.forget(self.build)
        self.table = None
        self._next_learn = 0.0
        self.state = "learning"

    # ------------------------------------------------------------------ polling
    def _poll(self) -> None:
        t = self.table
        pm = self.pm
        now = self.now()
        self._tick += 1
        track_every = max(1, round(self.poll_hz * 0.4))
        slow = (self._tick - 1) % track_every == 0 or not self._decks
        old = {d.deck: d for d in self._decks}
        readings: List[DeckReading] = []
        any_ok = False
        if slow:
            self._find_aliases(t)
            del self.notes[:-100]
        for i, chains in enumerate(t.decks):
            r = DeckReading(deck=i + 1)
            if i in self._aliased:
                readings.append(r)       # same memory as an earlier deck: not a deck of its own
                continue
            prev = old.get(i + 1)
            bpm = read_field(pm, chains.get("bpm"), "bpm", t.tempo_encoding)
            pos = read_field(pm, chains.get("playhead"), "playhead")
            if bpm is not None and pos is not None and plausible("bpm", bpm) and plausible("playhead", pos):
                any_ok = True
            if slow or prev is None:
                path = read_field(pm, chains.get("anlz_path"), "anlz_path") or ""
                info = read_field(pm, chains.get("track_info"), "track_info") or ""
            else:
                path, info = prev.anlz_path, ""
            r.anlz_path = path if bpm and plausible("bpm", bpm) and plausible("anlz_path", path) else ""
            r.loaded = bool(r.anlz_path)
            facts = self.library.get(r.anlz_path) if r.loaded else None
            if r.loaded and info and slow:
                r.title, r.artist, r.album = parse_track_info(info)
            elif r.loaded and prev is not None and prev.anlz_path == r.anlz_path:
                r.title, r.artist, r.album = prev.title, prev.artist, prev.album
            if facts and not r.title:
                r.title, r.artist = facts.title, facts.artist
            r.bpm = float(bpm or 0.0)
            r.raw_bpm, r.raw_playhead = bpm, pos
            tr = self._track.setdefault(i, _DeckTrack())
            if pos is not None:
                r.seconds = pos / t.sample_rate
                self._motion(tr, pos, now, t.sample_rate)
            r.playing = tr.playing and r.loaded
            if facts:
                self._place(r, facts)
                self._self_check(r, tr, facts)
            readings.append(r)
        self._master(readings)
        if (t.deck_numbers_assumed or len(t.decks) < 2) and self._tick % 250 == 0:
            if Discovery(pm, self.library, self.now, self.sleep).extend(t):
                self.store.save(t)
                self.notes.append(f"found all {len(t.decks)} decks")
                if self._master_learner is not None:
                    self._start_master_learner()
        with self._lock:
            self._decks = readings
        if any_ok:
            self._broken_since = None
        elif self._broken_since is None:
            self._broken_since = now
        elif now - self._broken_since > BROKEN_S:
            self._relearn("the offsets stopped reading anything")
            return
        for fn in list(self._listeners):
            try:
                fn(self)
            except Exception:
                log.exception("rekordbox listener failed")

    def _find_aliases(self, t: OffsetTable) -> None:
        """Decks whose playhead resolves to the same address as an earlier deck's. A table
        with wrong deck slots can point two decks at one player; showing it twice would
        make two decks follow one track."""
        seen: Dict[int, int] = {}
        aliased: Dict[int, int] = {}
        for i, chains in enumerate(t.decks):
            c = chains.get("playhead")
            addr = c.resolve(self.pm) if c is not None else None
            if addr is None:
                continue
            if addr in seen:
                aliased[i] = seen[addr]
            else:
                seen[addr] = i
        for i, j in aliased.items():
            if self._aliased.get(i) != j:
                note = f"deck {i + 1} reads the same memory as deck {j + 1}; ignoring it"
                log.warning("rekordbox reader: %s", note)
                self.notes.append(note)
        self._aliased = aliased

    def _motion(self, tr: _DeckTrack, pos: int, now: float, sr: float) -> None:
        if tr.last_pos is not None:
            dt = max(1e-3, now - tr.last_t)
            moved = pos - tr.last_pos
            if moved != 0:
                jumped = moved < 0 or (moved / dt / sr > 8.0 and moved > sr * 0.2)
                if jumped:
                    # A seek, track change, or loop wrap resets the speed fit. A lone
                    # jump while paused does not mean that playback has started.
                    tr.changes = []
                    tr.speed, tr.speed_t = 0.0, -1e9
                if not jumped or tr.playing:
                    tr.moved_t = now
                tr.changes.append((now, pos))
                while tr.changes and now - tr.changes[0][0] > SPEED_FIT_S:
                    tr.changes.pop(0)
                pts = tr.changes
                if len(pts) >= 3 and pts[-1][0] - pts[0][0] >= SPEED_WINDOW_S:
                    n = len(pts)
                    mt = sum(p[0] for p in pts) / n
                    mp = sum(p[1] for p in pts) / n
                    var = sum((p[0] - mt) ** 2 for p in pts)
                    if var > 0:
                        speed = sum((p[0] - mt) * (p[1] - mp) for p in pts) / var / sr
                        if 0.0 <= speed < 4.0:
                            tr.speed, tr.speed_t = speed, now
            if now - tr.moved_t > STILL_S:
                tr.speed, tr.speed_t, tr.playing, tr.changes = 0.0, -1e9, False, []
            else:
                tr.playing = tr.speed > 0.05 if tr.speed_t > -1e8 else True   # moving, speed not measured yet
        tr.last_pos, tr.last_t = pos, now

    def _place(self, r: DeckReading, facts: TrackFacts) -> None:
        r.original_bpm = facts.bpm_at(r.seconds)
        r.beat, r.beat_in_bar = facts.beat_at(r.seconds)
        r.phrases = facts.phrases
        for k, ph in enumerate(facts.phrases):
            if ph.start_beat <= r.beat < ph.start_beat + ph.beats:
                r.phrase = ph.section
                nxt = facts.phrases[k + 1] if k + 1 < len(facts.phrases) else None
                r.next_phrase = nxt.section if nxt else ""
                r.beats_to_next = (nxt.start_beat - r.beat) if nxt else None
                break
        else:
            last = facts.phrases[-1] if facts.phrases else None
            if last is not None and r.beat >= last.start_beat + last.beats:
                r.phrase = "outro"          # past rekordbox's last phrase: the track's tail

    def _self_check(self, r: DeckReading, tr: _DeckTrack, facts: TrackFacts) -> None:
        now = self.now()
        if not r.playing or tr.speed <= 0 or not r.original_bpm or now - tr.speed_t > 2 * SPEED_WINDOW_S:
            return
        if r.beat >= len(facts.grid):
            return                      # past the grid: no tempo to compare with
        if bpm_matches(r.bpm, r.original_bpm * tr.speed, tol=0.03):
            self._agree += 1
            self._doubt_since = None
            if not self.table.confirmed and self._agree >= CONFIRM_LOOKS:
                self.table.confirmed = True
                self.store.save(self.table)
                self.detail = "confirmed against the beat grid"
        else:
            if self._doubt_since is None or now - self._doubt_last > 1.0:
                self._doubt_since = now          # disagreement has to be continuous
            self._doubt_last = now
            if now - self._doubt_since >= DOUBT_S:
                self._relearn(f"deck {r.deck} tempo {r.bpm:.2f} stopped matching the grid "
                              f"({r.original_bpm:.2f} x speed {tr.speed:.3f})")

    def _start_master_learner(self, known: Optional[List[Chain]] = None) -> None:
        t = self.table
        known = t.master_chains() if known is None else known
        self._master_learner = MasterLearner(MasterLearner.candidates_from(
            list(self.store.hints(self.version)) + [t], t), known=known)

    def _master_value(self, chain: Chain, n: int) -> Optional[int]:
        v = read_field(self.pm, chain, "master")
        return v if v is not None and 0 <= v < n else None

    def _master(self, readings: List[DeckReading]) -> None:
        """Which deck is master: rekordbox's own index through the saved chains (the
        first that reads, then alternates), else rekordbox's rule of thumb. Chains that
        stop reading, name an empty deck, or contradict a deck playing alone are dropped,
        and the chain is learned again from play."""
        now = self.now()
        t = self.table
        n = len(readings)
        playing = [r.deck - 1 for r in readings if r.playing]
        loaded = {r.deck - 1 for r in readings if r.loaded}
        if len(playing) == 1:
            if self._solo is None or self._solo[0] != playing[0]:
                self._solo = (playing[0], now)
        else:
            self._solo = None
        solo = self._solo[0] if self._solo and now - self._solo[1] >= SOLO_S else None

        idx = self.raw_master = None
        active = None
        for chain in t.master_chains() if t else []:
            v = self._master_value(chain, n)
            usable = v is not None and (v in loaded or not loaded)
            if usable:
                self._master_lost_since.pop(chain, None)
                if idx is None:
                    idx, active = v, chain
            elif playing:
                self._master_lost_since.setdefault(chain, now)
        if active is not None:
            self.raw_master = idx
            self._check_master(active, idx, solo, now)
        self._drop_lost_master_chains(now)
        if active is not None and active != t.master and self.table is t:
            # the master chain is gone (for now) but an alternate works: use it first
            if now - self._master_lost_since.get(t.master, now) >= MASTER_LOST_S:
                chains = t.master_chains()
                chains.remove(active)
                t.set_master_chains([active] + chains)
                self.store.save(t)
                self.notes.append(f"master deck now read through {active.text()}")

        if idx is None and t is not None and not t.master_chains() and self._master_learner is None:
            self._start_master_learner()
        if idx is None and self._master_learner is not None:
            if self._tick % 25 == 0:
                self._master_learner.observe(self.pm, playing)
                ranked = self._master_learner.ranked()
                if ranked:
                    t.set_master_chains(ranked + t.master_chains())
                    self._master_learner = None
                    self._master_lost_since = {}
                    self.store.save(t)
                    self.notes.append(f"master deck found at {ranked[0].text()}")
        elif idx is not None:
            self._master_learner = None
        if idx is None:
            # no working master chain: rekordbox's rule of thumb. The last known master stays
            # master while it plays; otherwise the deck that has been playing longest.
            if self._sticky_master not in playing:
                self._sticky_master = playing[0] if playing else self._sticky_master
            idx = self._sticky_master
        else:
            self._sticky_master = idx
        for r in readings:
            r.master = idx is not None and r.deck - 1 == idx

    def _check_master(self, chain: Chain, idx: int, solo: Optional[int], now: float) -> None:
        if solo is None or idx == solo:
            self._master_wrong_since = None
            return
        if self._master_wrong_since is None:
            self._master_wrong_since = now
        elif now - self._master_wrong_since >= MASTER_WRONG_S:
            self._master_wrong_since = None
            self._drop_master_chain(chain, f"master deck chain {chain.text()} said deck {idx + 1} "
                                           f"while only deck {solo + 1} played")

    def _drop_lost_master_chains(self, now: float) -> None:
        t = self.table
        if t is None:
            return
        chains = t.master_chains()
        lost = [c for c in chains if now - self._master_lost_since.get(c, now) >= MASTER_LOST_S]
        if lost and len(lost) == len(chains):
            # nothing reads any more: learn the chain again from play. The old chains stay
            # candidates that come back quickly if rekordbox fills them in again.
            why = f"master deck chain {chains[0].text()} stopped reading; learning it again"
            log.warning("rekordbox reader: %s", why)
            self.notes.append(why)
            t.set_master_chains([])
            self._master_lost_since = {}
            self.store.save(t)
            self._start_master_learner(known=chains)

    def _drop_master_chain(self, chain: Chain, why: str) -> None:
        t = self.table
        log.warning("rekordbox reader: %s", why)
        self.notes.append(why)
        t.set_master_chains([c for c in t.master_chains() if c != chain])
        self._master_lost_since.pop(chain, None)
        self.store.save(t)
        if not t.master_chains():
            self._start_master_learner()

    # ------------------------------------------------------------------ reading out
    def readings(self) -> List[DeckReading]:
        with self._lock:
            return list(self._decks)

    def master_reading(self) -> Optional[DeckReading]:
        for r in self.readings():
            if r.master:
                return r
        return None

    def status(self) -> dict:
        t = self.table
        return {
            "enabled": self.enabled, "state": self.state, "detail": self.detail,
            "version": self.version, "build": self.build,
            "offsets": None if t is None else {
                "origin": t.origin, "confirmed": t.confirmed, "decks": len(t.decks),
                "track_info": any("track_info" in d for d in t.decks),
                "master": t.master is not None, "deck_numbers_assumed": t.deck_numbers_assumed},
            "notes": self.notes[-8:], "notice": NOTICE,
        }

    def xdj_decks(self):
        """The same Deck objects the Pro DJ Link code produces, so the engine, DeckFollower
        and deck_to_music work unchanged."""
        from ..xdj.decks import Deck
        out = {}
        for r in self.readings():
            track = TrackInfo(title=r.title, artist=r.artist, deck=str(r.deck), bpm=r.original_bpm)
            out[r.deck] = Deck(player=r.deck, playing=r.playing, on_air=r.playing, master=r.master,
                               bpm=r.bpm, beat=r.beat, beat_in_bar=r.beat_in_bar, track=track,
                               phrases=list(r.phrases), track_key=(r.anlz_path,) if r.loaded else None)
        return out
