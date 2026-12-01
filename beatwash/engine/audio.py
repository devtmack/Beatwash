# SPDX-License-Identifier: GPL-3.0-or-later
"""Beat, energy and section tracking from live audio.

Plain numpy, no GPL or non-commercial models, cheap enough to run inside the audio
callback. It does three jobs:

1. **Tempo and beat phase.** An onset envelope (spectral flux, weighted to the low end)
   is autocorrelated over the last 8 seconds to find the tempo, then a comb over the
   envelope finds where the beats fall. A gentle phase-locked loop keeps the beat
   counter smooth instead of jumping.
2. **Energy and kick.** Loudness against a slow automatic gain, so a quiet room and a
   loud club both use the full 0..1 range.
3. **Sections.** Bar by bar, from loudness, spectral flux, low-end level and kick
   density (kick-band onsets per bar): no steady kick means a breakdown, or a build if
   the highs and flux are rising or the kick is rolling faster; the kick coming back
   after that is the drop. The start of playback is the intro until the bass and level
   come in, and after a drop a thinning, quieter mix with the kick still going is the
   outro. Changes snap to the phrase grid (4, 8, 16 and 32 bars from the section's
   start): one off-grid bar, like a fill, isn't enough. Each guess carries a
   ``section_confidence`` the engine uses to keep the looks softer when it's unsure.
   rekordbox's phrases replace all of this when the XDJ link is up.
"""

from __future__ import annotations

import math
import threading
import time
import wave
from collections import deque
from typing import Any, List, Optional

import numpy as np

from .music import MusicSource, MusicState

SR = 44100
HOP = 512
WIN = 1024
FPS = SR / HOP               # onset frames per second (~86)
HISTORY_S = 8.0
MIN_BPM, MAX_BPM = 80.0, 180.0
PREFERRED_BPM = 125.0


class BeatTracker:
    def __init__(self, sr: int = SR) -> None:
        self.sr = sr
        self.window = np.hanning(WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(WIN, 1.0 / sr)
        self.low = (freqs >= 35) & (freqs <= 150)
        self.high = freqs >= 4000
        self.weights = np.where(freqs < 200, 3.0, np.where(freqs < 2000, 1.0, 0.6)).astype(np.float32)
        self.buf = np.zeros(0, dtype=np.float32)
        self.prev_mag: Optional[np.ndarray] = None
        self.prev_lin: Optional[np.ndarray] = None
        n = int(HISTORY_S * FPS)
        self.onset: deque[float] = deque(maxlen=n)
        self.low_onset: deque[float] = deque(maxlen=n)     # kick-band flux: dance music's beat lives here
        self.low_env: deque[float] = deque(maxlen=n)
        self.frames = 0
        # tempo / phase
        self.bpm = 0.0
        self.confidence = 0.0
        self.beat = 0.0                # continuous beat counter
        self._last_analysis = 0
        self._bpm_votes: deque = deque(maxlen=6)
        self.phase_sharpness = 0.0
        self._kick_ref = 0.0
        self._locked = False
        # loudness
        self.rms = 0.0
        self.gain_ref = 1e-3
        self.energy = 0.0
        self.kick = 0.0
        self.silent_frames = 0
        # sections
        self.section = "intro"
        self.section_start = 0.0
        self.section_beats = 0.0
        self.section_confidence = 0.0
        self._bars: List[dict] = []            # per finished bar: rms, low, high, flux, kicks
        self._cur_bar = -1
        self._acc = self._new_acc()
        self._kick_above = False
        self._kick_gap = 0
        self._pending: Optional[tuple] = None  # (section, start beat) waiting for a second bar
        self._seen_drop = False
        self._drop_ref: Optional[dict] = None  # typical drop bar, for telling an outro
        self._intro_ref: Optional[dict] = None
        self._full_ref: Optional[dict] = None
        self.kick_present = False
        self._beat_peak = 0.0
        self._beat_ref = 0.0
        self._quiet_beats = 0
        self.downbeat_known = False
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ input
    def feed(self, samples: np.ndarray) -> None:
        """Mono float samples in -1..1 at ``self.sr``."""
        samples = np.asarray(samples, dtype=np.float32)
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        self.buf = np.concatenate([self.buf, samples])
        while len(self.buf) >= WIN:
            self._frame(self.buf[:WIN])
            self.buf = self.buf[HOP:]

    def _frame(self, x: np.ndarray) -> None:
        with self.lock:
            mag = np.abs(np.fft.rfft(x * self.window)).astype(np.float32)
            logmag = np.log1p(100.0 * mag)
            prev_mag = logmag if self.prev_mag is None else self.prev_mag
            prev_lin = mag if self.prev_lin is None else self.prev_lin
            flux = np.maximum(0.0, logmag - prev_mag)
            # Kick-band flux on linear magnitude: the log above evens out loud and quiet,
            # which is right for finding the tempo but lets room noise look like a kick.
            low_flux = float(np.maximum(0.0, mag[self.low] - prev_lin[self.low]).sum())
            self.prev_mag, self.prev_lin = logmag, mag
            onset = float((flux * self.weights).sum())
            low = float(mag[self.low].sum())
            high = float(mag[self.high].sum())
            self.onset.append(onset)
            self.low_onset.append(low_flux)
            self.low_env.append(low)
            self.frames += 1

            rms = float(np.sqrt(np.mean(x * x)))
            self.rms = 0.9 * self.rms + 0.1 * rms
            # slow automatic gain: falls over ~30 s, jumps up to louder peaks
            self.gain_ref = max(self.gain_ref * (1 - 1 / (30 * FPS)), self.rms, 1e-4)
            self.energy = min(1.0, self.rms / self.gain_ref)
            self.silent_frames = self.silent_frames + 1 if rms < 2e-4 else 0
            if self.silent_frames == int(2 * FPS):
                self._reset_sections()          # silence: the next sound starts a new track
            # Kick density: rising edges of kick-band flux over a share of a real kick.
            above = self._kick_ref > 0 and low_flux > 0.35 * self._kick_ref
            self._kick_gap += 1
            if above and not self._kick_above and self.bpm > 0 and self._kick_gap >= 60.0 * FPS / self.bpm / 5:
                self._acc["kicks"] += 1
                self._kick_gap = 0
            self._kick_above = above

            if self.bpm > 0:
                # Each beat's window runs from half a beat before it to half a beat after,
                # so a kick that lands a hair early still counts for its own beat.
                before = math.floor(self.beat + 0.5)
                self.beat += self.bpm / 60.0 / FPS
                self._beat_peak = max(self._beat_peak, low)
                if math.floor(self.beat + 0.5) != before:
                    self._end_of_beat(before)
                self._accumulate_bar(low, high, onset, rms)
            if self.frames - self._last_analysis >= int(FPS / 4):
                self._last_analysis = self.frames
                self._analyse()
            # kick: low-end now vs recent average
            if len(self.low_env) > 20:
                recent = np.fromiter(self.low_env, dtype=np.float32)[-int(FPS * 2):]
                ref = float(np.percentile(recent, 90)) + 1e-6
                self.kick = max(0.0, min(1.0, low / ref))

    # ------------------------------------------------------------------ tempo
    def _analyse(self) -> None:
        if len(self.onset) < FPS * 3:
            return
        env = np.fromiter(self.onset, dtype=np.float32)
        env = env - env.mean()
        if not env.any():
            return
        n = len(env)
        spec = np.fft.rfft(env, 2 * n)
        ac = np.fft.irfft(spec * np.conj(spec))[:n]
        ac /= ac[0] + 1e-9
        lags = np.arange(n)
        with np.errstate(divide="ignore"):
            bpms = 60.0 * FPS / np.maximum(lags, 1)
        valid = (bpms >= MIN_BPM) & (bpms <= MAX_BPM)
        prior = np.exp(-0.5 * (np.log2(np.maximum(bpms, 1) / PREFERRED_BPM) / 0.5) ** 2)
        score = np.where(valid, ac * prior, -np.inf)
        lag = int(np.argmax(score))
        if not np.isfinite(score[lag]) or lag < 2:
            return
        # refine to a fractional lag with a parabola through the peak
        a, b, c = ac[lag - 1], ac[lag], ac[min(lag + 1, n - 1)]
        denom = a - 2 * b + c
        frac = 0.5 * (a - c) / denom if denom else 0.0
        period = lag + max(-0.5, min(0.5, frac))
        bpm = 60.0 * FPS / period
        self._bpm_votes.append(bpm)
        votes = np.array(self._bpm_votes)
        stable = votes.std() < 1.5 if len(votes) >= 3 else False
        self.confidence = float(max(0.0, min(1.0, ac[lag] * 2))) * (1.0 if stable else 0.5)
        # Phase and fine tempo come from the kick band only. Hats sit on the off-beat, so
        # locking to the full envelope during a build would put the beat half a beat out.
        # With no clear kick (breaks, builds) the tempo is held and the counter free-runs.
        low = np.fromiter(self.low_onset, dtype=np.float32)
        recent = low[-int(4 * period):] if len(low) > 4 * period else low
        peak = float(recent.max()) if len(recent) else 0.0
        # Remember how strong a real kick is; decays slowly so a quieter track can take over.
        self._kick_ref = max(self._kick_ref * 0.999, peak)   # half-life about 3 minutes
        # A kick is there when most of the last four beats have a strong low-band hit,
        # not just one: noise and the odd bass note spike once, a kick drum every beat.
        per = max(1, int(period))
        hits = sum(1 for j in range(4) if len(recent) >= (j + 1) * per
                   and recent[len(recent) - (j + 1) * per:len(recent) - j * per].max() > 0.4 * self._kick_ref)
        kick = hits >= 3 and peak > 4 * (float(np.median(recent)) + 1e-9)
        self.kick_present = kick
        if self.bpm == 0 or (kick and stable and abs(bpm - self.bpm) > 2.0):
            self.bpm = float(np.median(votes))     # first or new tempo: jump to it
        # Otherwise the phase loop fine-tunes the tempo. The autocorrelation alone is only
        # good to a few tenths of a BPM, which drifts visibly over an 8-bar breakdown.
        self._locked = False
        if kick:
            self._lock_phase(low - low.mean(), 60.0 * FPS / self.bpm)

    def _lock_phase(self, env: np.ndarray, period: float) -> None:
        """Find where beats fall in the envelope and nudge the beat counter toward it."""
        p = period
        k = int(len(env) // p) - 1
        scores = np.empty(int(p))
        for off in range(int(p)):
            idx = (len(env) - 1 - off - np.arange(k) * p).astype(int)
            idx = idx[idx >= 0]
            scores[off] = env[idx].sum()
        best_off = int(np.argmax(scores))
        sharp = (scores[best_off] - scores.mean()) / (scores.std() + 1e-9)
        self.phase_sharpness = float(sharp)
        if sharp < 2.5:          # no clear beat in the kick band: don't steer by noise
            return
        # The most recent beat was best_off frames ago, plus about half a window of
        # analysis delay: the phase now is that over the period.
        target = (best_off + (WIN / 2) / HOP) / p
        cur = self.beat - math.floor(self.beat)
        err = (target - cur + 0.5) % 1.0 - 0.5
        self._locked = True
        if self.confidence > 0.2 and abs(err) < 0.2:
            self.beat += 0.25 * err
            # second-order loop: a steady phase error means the tempo is slightly off
            self.bpm += max(-0.2, min(0.2, 2.0 * err))
        else:
            self.beat += 0.25 * err if self.confidence > 0.2 else err

    # ------------------------------------------------------------------ downbeat
    def _end_of_beat(self, beat: int) -> None:
        """Called once per beat with that beat's strongest low-band level.

        The tempo tracker knows where beats are but not which one starts the bar. Dance
        music brings the kick back after a breakdown or build on the first beat of a
        phrase, so when the kick returns after a gap of a bar or more, that beat becomes
        beat 1 of a bar. Until the first breakdown the bar line is a guess."""
        peak, self._beat_peak = self._beat_peak, 0.0
        self._beat_ref = max(self._beat_ref * 0.995, peak)
        if self._beat_ref <= 0:
            return
        if peak < 0.25 * self._beat_ref:
            self._quiet_beats += 1
            return
        if peak > 0.5 * self._beat_ref and self._quiet_beats >= 4 and self.confidence > 0.3:
            shift = beat % 4
            if shift:
                self.beat -= shift          # whole beats only: the phase stays where it is
                self._cur_bar = int(math.floor(self.beat)) // 4
            self.downbeat_known = True
            self.section_start = float(beat - shift)
        self._quiet_beats = 0

    # ------------------------------------------------------------------ sections
    @staticmethod
    def _new_acc() -> dict:
        return {"low": 0.0, "high": 0.0, "flux": 0.0, "rms": 0.0, "kicks": 0, "n": 0}

    def _reset_sections(self) -> None:
        self.section, self.section_beats, self.section_confidence = "intro", 0.0, 0.0
        self.section_start = math.floor(self.beat)
        self._bars, self._pending = [], None
        self._seen_drop, self._drop_ref, self._intro_ref, self._full_ref = False, None, None, None

    def _accumulate_bar(self, low: float, high: float, flux: float, rms: float) -> None:
        bar = int(math.floor(self.beat)) // 4
        if bar != self._cur_bar:
            a = self._acc
            if a["n"]:
                n = a["n"]
                self._bars.append({"low": a["low"] / n, "high": a["high"] / n, "flux": a["flux"] / n,
                                   "rms": a["rms"] / n, "kicks": a["kicks"]})
                self._bars = self._bars[-64:]
                self._update_section(bar * 4.0)
            self._cur_bar = bar
            self._acc = self._new_acc()
        a = self._acc
        a["low"] += low
        a["high"] += high
        a["flux"] += flux
        a["rms"] += rms
        a["n"] += 1

    def _rising(self) -> bool:
        """Highs (snare rolls, noise risers) climbing over the last few bars."""
        if len(self._bars) < 3:
            return False
        return self._bars[-1]["high"] > self._bars[-3]["high"] * 1.12

    def _classify(self, cur: str, bars_in: float) -> tuple:
        """The section the last bar sounds like, and how clear that is (0..1)."""
        b = self._bars[-1]
        k = b["kicks"]
        clear = 1.0 if k in (0, 4) or k >= 8 else 0.7
        full = self._full_ref
        # Builds are bright: snare rolls and noise risers lift the highs well over the full mix's.
        bright = full is not None and b["high"] > 1.3 * full["high"]
        very_bright = full is not None and b["high"] > 2.0 * full["high"]
        if k >= 6:                                   # kick rolling faster: the build into a drop
            return "build", clear
        if k <= 1:
            if cur == "outro":                       # the track fading out
                return "outro", 0.6
            if bright or (full is None and (cur == "build" or self._rising())):
                return "build", clear
            return ("build" if cur == "build" and self._rising() else "break"), clear
        # A steady kick. A build that keeps it going is still bright and has no bass yet;
        # the drop brings the bass back.
        bass_gone = full is not None and b["low"] < 0.6 * full["low"]
        if very_bright and cur in ("intro", "groove") or (cur == "build" and bright and (bass_gone or k >= 5)):
            return "build", 0.7
        if cur in ("build", "break"):
            return "drop", clear
        if cur == "intro":
            ref = self._intro_ref
            if bars_in >= 16 or (ref and (b["low"] > 1.3 * ref["low"] or b["rms"] > 1.3 * ref["rms"])):
                return "groove", 0.6
            return "intro", 0.6
        d = self._drop_ref
        thinning = d is not None and b["rms"] < 0.7 * d["rms"] and b["low"] < 0.75 * d["low"]
        if cur == "drop":
            if bars_in < 8 or not d or (b["rms"] > 0.85 * d["rms"] and b["low"] > 0.8 * d["low"]):
                return "drop", clear
            return ("outro" if thinning else "groove"), 0.6
        if self._seen_drop and thinning:
            return "outro", 0.6
        if cur == "outro" and d is not None and b["rms"] < 0.85 * d["rms"]:
            return "outro", 0.6
        return "groove", clear

    def _update_section(self, bar_beat: float) -> None:
        if not self._bars:
            return
        cur = self.section
        bars_in = (bar_beat - self.section_start) / 4.0
        b = self._bars[-1]
        if cur == "intro" and self._intro_ref is None and len(self._bars) >= 2:
            self._intro_ref = dict(b)
        keys = ("rms", "low", "high", "flux", "kicks")
        if cur == "drop":                            # what this track's drop sounds like
            d = self._drop_ref
            self._drop_ref = dict(b) if d is None else {key: 0.8 * d[key] + 0.2 * b[key] for key in keys}
        if cur in ("groove", "drop") and b["kicks"] >= 2:   # the full mix, for telling the bass is gone
            f = self._full_ref
            self._full_ref = dict(b) if f is None else {key: 0.9 * f[key] + 0.1 * b[key] for key in keys}
        if len(self._bars) < 2:
            return
        raw, clear = self._classify(cur, bars_in)
        on_grid = abs(bars_in - 8 * round(bars_in / 8)) < 0.5
        tempo = min(1.0, self.confidence * 1.5)
        if raw == cur:
            self._pending = None
            self.section_confidence = round(0.4 * tempo + 0.6 * clear, 2)
            return
        # Change on the phrase grid, or the kick coming back (the drop is the moment): take it now.
        # Off the grid it needs a second bar, so a one-bar fill or a dropped kick doesn't count.
        if on_grid or raw == "drop" or (self._pending and self._pending[0] == raw):
            start = bar_beat - 4.0 if not self._pending or self._pending[0] != raw else self._pending[1]
            if raw == "drop":
                start = bar_beat - 4.0
            grid = self.section_start + 32.0 * round((start - self.section_start) / 32.0)
            if abs(start - grid) <= 4.0:             # within a bar of the grid: snap to it
                start = grid
            self.section = raw
            self.section_start = float(start)
            self.section_beats = 32.0 if raw == "build" else 0.0   # builds usually run 8 bars
            if raw == "drop":
                self._seen_drop = True
            self._pending = None
            self.section_confidence = round((0.4 * tempo + 0.6 * clear) * (1.0 if on_grid else 0.7), 2)
        else:
            self._pending = (raw, bar_beat - 4.0)
            self.section_confidence = round(0.5 * (0.4 * tempo + 0.6 * clear), 2)

    # ------------------------------------------------------------------ output
    def snapshot(self) -> MusicState:
        with self.lock:
            playing = self.silent_frames < 2 * FPS and self.bpm > 0
            return MusicState(source="audio", playing=playing, bpm=round(self.bpm, 1), beat=self.beat,
                              energy=self.energy, kick=self.kick, section=self.section,
                              section_start=self.section_start, section_beats=self.section_beats,
                              confidence=self.confidence, section_confidence=self.section_confidence)


class AudioInput(MusicSource):
    """Live input from a sound card (mic or line-in)."""

    name = "audio"

    def __init__(self, device=None) -> None:
        self.device = device
        self.tracker = BeatTracker()
        self._stream: Any = None              # sounddevice.InputStream while open
        self.error = ""
        self._t_snap = time.monotonic()
        self._next_try = 0.0
        self._wanted = False

    @staticmethod
    def devices() -> List[dict]:
        try:
            import sounddevice as sd
            return [{"index": i, "name": d["name"], "channels": d["max_input_channels"]}
                    for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
        except Exception:
            return []

    def start(self) -> None:
        self._wanted = True
        self._next_try = time.monotonic() + 5.0
        try:
            import sounddevice as sd
            self._stream = sd.InputStream(device=self.device, channels=1, samplerate=SR, blocksize=HOP,
                                          dtype="float32", callback=self._cb)
            self._stream.start()
            self.error = ""
        except Exception as e:
            self.error = f"No audio input: {e}"

    def _cb(self, indata, frames, t, status) -> None:
        self.tracker.feed(indata[:, 0])

    def stop(self) -> None:
        self._wanted = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
        self._stream = None

    def state(self, now: Optional[float] = None) -> MusicState:
        self._keep_alive()
        return self.tracker.snapshot()

    def _keep_alive(self) -> None:
        """Reopen the input if it died (USB sound card pulled, driver reset). Tries every 5 s."""
        if not self._wanted or time.monotonic() < self._next_try:
            return
        alive = self._stream is not None and getattr(self._stream, "active", True)
        if alive:
            return
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self.start()

    def describe(self) -> dict:
        return {"name": self.name, "device": self.device, "error": self.error,
                "running": self._stream is not None}


class FileInput(MusicSource):
    """Plays a WAV file through the tracker in real time (for testing with a recorded mix)."""

    name = "file"

    def __init__(self, path: str, loop: bool = True) -> None:
        self.path = path
        self.loop = loop
        self.tracker = BeatTracker()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="file-input")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            data, sr = read_wav(self.path)
            if sr != SR:   # the tracker's frame rate assumes 44.1 kHz
                n = int(len(data) * SR / sr)
                data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
                sr = SR
            t0 = time.monotonic()
            for i in range(0, len(data), HOP):
                if self._stop.is_set():
                    return
                self.tracker.feed(data[i:i + HOP])
                ahead = (i + HOP) / sr - (time.monotonic() - t0)
                if ahead > 0:
                    time.sleep(ahead)
            if not self.loop:
                return

    def state(self, now: Optional[float] = None) -> MusicState:
        m = self.tracker.snapshot()
        m.source = "file"
        return m


def read_wav(path: str):
    with wave.open(path, "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}[width]
    x: np.ndarray = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    if width == 1:
        x = (x - 128) / 128
    else:
        x /= float(2 ** (8 * width - 1))
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr
