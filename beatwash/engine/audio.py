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
3. **Sections.** Bar by bar: kick gone means break or build (rising highs = build),
   kick back after that means drop. Audio can't know intros and outros; those come
   from rekordbox's phrases when the XDJ link is up.
"""

from __future__ import annotations

import math
import threading
import time
import wave
from collections import deque
from typing import List, Optional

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
        self.onset = deque(maxlen=n)
        self.low_onset = deque(maxlen=n)     # kick-band flux: dance music's beat lives here
        self.low_env = deque(maxlen=n)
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
        self.section = "groove"
        self.section_start = 0.0
        self._bar_low: List[float] = []
        self._bar_high: List[float] = []
        self._bar_energy: List[float] = []
        self._cur_bar = -1
        self._acc = {"low": 0.0, "high": 0.0, "energy": 0.0, "n": 0}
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
            if self.prev_mag is None:
                self.prev_mag, self.prev_lin = logmag, mag
            flux = np.maximum(0.0, logmag - self.prev_mag)
            # Kick-band flux on linear magnitude: the log above evens out loud and quiet,
            # which is right for finding the tempo but lets room noise look like a kick.
            low_flux = float(np.maximum(0.0, mag[self.low] - self.prev_lin[self.low]).sum())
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

            if self.bpm > 0:
                # Each beat's window runs from half a beat before it to half a beat after,
                # so a kick that lands a hair early still counts for its own beat.
                before = math.floor(self.beat + 0.5)
                self.beat += self.bpm / 60.0 / FPS
                self._beat_peak = max(self._beat_peak, low)
                if math.floor(self.beat + 0.5) != before:
                    self._end_of_beat(before)
                self._accumulate_bar(low, high)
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
    def _accumulate_bar(self, low: float, high: float) -> None:
        bar = int(math.floor(self.beat)) // 4
        if bar != self._cur_bar:
            if self._acc["n"]:
                self._bar_low.append(self._acc["low"] / self._acc["n"])
                self._bar_high.append(self._acc["high"] / self._acc["n"])
                self._bar_energy.append(self._acc["energy"] / self._acc["n"])
                self._bar_low = self._bar_low[-64:]
                self._bar_high = self._bar_high[-64:]
                self._bar_energy = self._bar_energy[-64:]
                self._update_section()
            self._cur_bar = bar
            self._acc = {"low": 0.0, "high": 0.0, "energy": 0.0, "n": 0}
        self._acc["low"] += low
        self._acc["high"] += high
        self._acc["energy"] += self.energy
        self._acc["n"] += 1

    def _update_section(self) -> None:
        if len(self._bar_low) < 4:
            return
        low_ref = float(np.percentile(self._bar_low[-32:], 80)) + 1e-9
        kick_now = self._bar_low[-1] > 0.45 * low_ref
        prev = self.section
        bars_in = (self.beat - self.section_start) / 4.0
        new = prev
        if not kick_now:
            highs = self._bar_high[-4:]
            rising = len(highs) >= 3 and highs[-1] > highs[0] * 1.15
            new = "build" if rising or prev == "build" else "break"
        else:
            if prev in ("break", "build"):
                new = "drop"
            elif prev == "drop" and bars_in < 16:
                new = "drop"
            else:
                e_ref = float(np.percentile(self._bar_energy[-32:], 80)) + 1e-9
                new = "drop" if self._bar_energy[-1] > 0.9 * e_ref and prev == "drop" else "groove"
        if new != prev:
            self.section = new
            self.section_start = math.floor(self.beat)

    # ------------------------------------------------------------------ output
    def snapshot(self) -> MusicState:
        with self.lock:
            playing = self.silent_frames < 2 * FPS and self.bpm > 0
            return MusicState(source="audio", playing=playing, bpm=round(self.bpm, 1), beat=self.beat,
                              energy=self.energy, kick=self.kick, section=self.section,
                              section_start=self.section_start, confidence=self.confidence)


class AudioInput(MusicSource):
    """Live input from a sound card (mic or line-in)."""

    name = "audio"

    def __init__(self, device=None) -> None:
        self.device = device
        self.tracker = BeatTracker()
        self._stream = None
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
    x = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    if width == 1:
        x = (x - 128) / 128
    else:
        x /= float(2 ** (8 * width - 1))
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr
