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
from .discover import Discovery, MasterLearner, parse_track_info
from .memory import ProcessMemory, open_rekordbox
from .offsets import OffsetStore, OffsetTable, build_id, exe_version, load_seeds, same_release
from .probe import bpm_matches, plausible, read_field
from .tracks import TrackFacts, TrackLibrary

log = logging.getLogger("beatwash.rekordbox")

NOTICE = ("Reads rekordbox's memory and analysis files on this computer to follow your decks. "
          "Read-only: it never changes rekordbox, its files or its library. rekordbox has no "
          "official API for this and its licence limits reverse engineering, so it's off "
          "unless you turn it on, and you use it at your own risk.")

CONFIRM_LOOKS = 25        # agreeing looks (tempo = grid x speed) to confirm a table
DOUBT_LOOKS = 250         # disagreeing looks in a row (about 5 s) before relearning
BROKEN_S = 8.0            # every chain broken this long: relearn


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

    @property
    def bar_beat(self) -> float:
        """Position in the bar, 0..4 (rkbx_link's "beat")."""
        return self.beat_in_bar + (self.beat % 1.0)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("phrases")
        return d


@dataclass
class _DeckTrack:
    last_pos: Optional[int] = None
    last_t: float = 0.0
    speed: float = 0.0
    playing: bool = False
    still: int = 0


class RekordboxReader:
    def __init__(self, data_dir: Path, enabled: bool = False,
                 opener: Callable[[], Optional[ProcessMemory]] = open_rekordbox,
                 now: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 library: Optional[TrackLibrary] = None, poll_hz: float = 50.0, max_decks: int = 4):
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
        self._decks: List[DeckReading] = []
        self._track: Dict[int, _DeckTrack] = {}
        self._agree = self._doubt = 0
        self._broken_since: Optional[float] = None
        self._next_try = 0.0
        self._learn_wait = 5.0
        self._tick = 0
        self._master_learner: Optional[MasterLearner] = None
        self._sticky_master: Optional[int] = None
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
            self._detach("waiting_for_rekordbox")
            return
        if self.table is None:
            self._choose_table()
            if self.table is None:
                return
        self._poll()

    def _attach(self, pm: ProcessMemory) -> None:
        self.pm = pm
        self.version = getattr(pm, "version", "") or exe_version(pm.exe_path)
        self.build = build_id(pm.exe_path, self.version) if pm.exe_path else f"{self.version or 'unknown'}-sim"
        self.table, self._decks, self._track = None, [], {}
        self._learn_wait, self._next_learn = 5.0, 0.0
        log.info("rekordbox %s attached (build %s)", self.version or "?", self.build)

    def _detach(self, state: str) -> None:
        if self.pm is not None:
            try:
                self.pm.close()
            except Exception:
                pass
        self.pm, self.table = None, None
        with self._lock:
            self._decks = []
        self.state = state

    # ------------------------------------------------------------------ choosing a table
    def check(self, table: OffsetTable) -> str:
        """'bad' (a chain reads nonsense), 'ok' (a loaded track's path reads back and
        exists), or 'unknown' (nothing loaded yet, nothing wrong)."""
        good = 0
        for d in table.decks:
            for name, chain in d.items():
                v = read_field(self.pm, chain, name)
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
        return "ok" if good else "unknown"

    def _choose_table(self) -> None:
        now = self.now()
        cached = self.store.load(self.build)
        if cached is not None:
            verdict = self.check(cached)
            if verdict != "bad":
                return self._use(cached, f"saved table for this build ({verdict})")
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
        out = Discovery(self.pm, self.library, self.now, self.sleep, hints=self.store.hints(self.version)).run()
        self.detail = out.detail
        self.notes = out.notes[-20:]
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
        self._agree = self._doubt = 0
        self._broken_since = None
        self._master_learner = None
        if table.master is None or read_field(self.pm, table.master, "master") is None:
            table.master = None
            self._master_learner = MasterLearner(MasterLearner.candidates_from(
                list(self.store.hints(self.version)) + [table], table))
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
        slow = self._tick % 25 == 1 or not self._decks
        old = {d.deck: d for d in self._decks}
        readings: List[DeckReading] = []
        any_ok = False
        for i, chains in enumerate(t.decks):
            r = DeckReading(deck=i + 1)
            prev = old.get(i + 1)
            bpm = read_field(pm, chains.get("bpm"), "bpm")
            pos = read_field(pm, chains.get("playhead"), "playhead")
            if bpm is not None and pos is not None and plausible("bpm", bpm) and plausible("playhead", pos):
                any_ok = True
            if slow or prev is None:
                path = read_field(pm, chains.get("anlz_path"), "anlz_path") or ""
                info = read_field(pm, chains.get("track_info"), "track_info") or ""
            else:
                path, info = prev.anlz_path, ""
            r.anlz_path = path if plausible("anlz_path", path) else ""
            r.loaded = bool(r.anlz_path)
            facts = self.library.get(r.anlz_path) if r.loaded else None
            if info and slow:
                r.title, r.artist, r.album = parse_track_info(info)
            elif prev is not None:
                r.title, r.artist, r.album = prev.title, prev.artist, prev.album
            if facts and not r.title:
                r.title, r.artist = facts.title, facts.artist
            r.bpm = float(bpm or 0.0)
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
                    self._master_learner = MasterLearner(MasterLearner.candidates_from(
                        list(self.store.hints(self.version)), t))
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

    def _motion(self, tr: _DeckTrack, pos: int, now: float, sr: float) -> None:
        if tr.last_pos is not None and now > tr.last_t:
            dt = now - tr.last_t
            moved = pos - tr.last_pos
            speed = moved / dt / sr
            if moved != 0 and -4.0 < speed < 4.0:
                tr.speed, tr.still = speed, 0
                tr.playing = speed > 0.05
            else:
                tr.still += 1
                if tr.still >= 3 or dt > 0.25:         # a few still looks: it stopped
                    tr.playing, tr.speed = False, 0.0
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

    def _self_check(self, r: DeckReading, tr: _DeckTrack, facts: TrackFacts) -> None:
        if not r.playing or tr.speed <= 0 or not r.original_bpm:
            return
        if bpm_matches(r.bpm, r.original_bpm * tr.speed, tol=0.03):
            self._agree += 1
            self._doubt = 0
            if not self.table.confirmed and self._agree >= CONFIRM_LOOKS:
                self.table.confirmed = True
                self.store.save(self.table)
                self.detail = "confirmed against the beat grid"
        else:
            self._doubt += 1
            if self._doubt >= DOUBT_LOOKS:
                self._relearn("tempo stopped matching the beat grid")

    def _master(self, readings: List[DeckReading]) -> None:
        playing = [r.deck - 1 for r in readings if r.playing]
        idx = None
        if self.table and self.table.master is not None:
            v = read_field(self.pm, self.table.master, "master")
            if v is not None and 0 <= v < len(readings):
                idx = v
        elif self._master_learner is not None:
            if self._tick % 25 == 0:
                self._master_learner.observe(self.pm, playing)
                best = self._master_learner.best()
                if best is not None:
                    self.table.master = best
                    self._master_learner = None
                    self.store.save(self.table)
                    self.notes.append(f"master deck found at {best.text()}")
        if idx is None:
            # no master pointer yet: rekordbox's rule of thumb, the deck that has been
            # playing longest stays master until it stops
            if self._sticky_master not in playing:
                self._sticky_master = playing[0] if playing else self._sticky_master
            idx = self._sticky_master
        for r in readings:
            r.master = idx is not None and r.deck - 1 == idx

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
