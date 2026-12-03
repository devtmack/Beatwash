# SPDX-License-Identifier: GPL-3.0-or-later
"""Open DMX style output for plain FTDI USB-DMX cables (DSD Tech SH-RS09B, Enttec Open DMX).

These cables have no processor of their own: the computer has to produce the DMX
signal itself. Each frame is a BREAK (line held low >= 88 us), a MARK AFTER BREAK
(>= 8 us), then the start code 0 and up to 512 channel bytes at 250 kbaud, 8N2.

The cable shows up on Windows as a COM port through FTDI's VCP driver, and on macOS as
/dev/cu.usbserial-* through Apple's built-in FTDI driver, so pyserial is enough on both
(it sets macOS's non-standard 250 kbaud with the IOSSIOSPEED call). A background thread resends the newest frame continuously, because DMX
fixtures expect a steady stream and many black out or freeze when it stops.
"""

from __future__ import annotations

import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .base import Output, Pacer, raise_thread_priority, windows_fine_timer

FTDI_VID = 0x0403
# FTDI's own product ids; the DSD Tech SH-RS09B and the Enttec Open DMX are FT232R (6001).
FTDI_CHIPS = {0x6001: "FT232R", 0x6010: "FT2232", 0x6011: "FT4232", 0x6014: "FT232H", 0x6015: "FT-X"}

# DMX512 (ANSI E1.11) limits for a transmitter.
DMX_BREAK_MIN_US = 92
DMX_MAB_MIN_US = 12
DMX_MAX_FPS = 44.0           # a full 513-slot packet takes about 22.7 ms on the wire
DMX_MAX_GAP_S = 1.0          # receivers may let go after about a second with no break


def list_serial_ports() -> List[dict]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out = []
    for p in list_ports.comports():
        if sys.platform == "darwin" and p.device.startswith("/dev/tty."):
            continue        # macOS lists each port twice; /dev/tty.* waits for carrier on open, use cu.*
        vid, pid = getattr(p, "vid", None), getattr(p, "pid", None)
        out.append({"device": p.device, "description": p.description or "",
                    "ftdi": vid == FTDI_VID, "serial": p.serial_number or "",
                    "vid": vid, "pid": pid, "chip": FTDI_CHIPS.get(pid or 0, "") if vid == FTDI_VID else ""})
    out.sort(key=lambda p: (not p["ftdi"], p["device"]))
    return out


def find_dmx_port() -> Optional[str]:
    ports = [p for p in list_serial_ports() if p["ftdi"]]
    return ports[0]["device"] if ports else None


def ftdi_on_usb() -> Optional[bool]:
    """Is an FTDI chip on the USB bus at all, with or without a driver giving it a port?
    None when this laptop can't say."""
    try:
        if sys.platform == "win32":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "Get-PnpDevice -PresentOnly | Where-Object InstanceId -like 'USB\\VID_0403*' "
                                "| Select-Object -ExpandProperty InstanceId"],
                               capture_output=True, text=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return "VID_0403" in r.stdout.upper()
        if sys.platform == "darwin":
            r = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w0"], capture_output=True, text=True, timeout=15)
            return '"idVendor" = 1027' in r.stdout
        root = Path("/sys/bus/usb/devices")
        if root.is_dir():
            return any((d / "idVendor").read_text().strip() == "0403" for d in root.iterdir() if (d / "idVendor").is_file())
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def _busy(error: str) -> bool:
    e = error.lower()
    return any(w in e for w in ("access is denied", "permission", "busy", "in use", "errno 13", "errno 16"))


def diagnose(port: Optional[str], error: str, ports: Optional[List[dict]] = None,
             usb: Optional[bool] = None, beatwash_running: bool = False,
             qlc_running: bool = False) -> Tuple[str, str]:
    """Why the cable didn't open, and what to do next, one line each. ``ports`` is
    ``list_serial_ports()`` and ``usb`` is ``ftdi_on_usb()``, passed in so tests can fake them."""
    ports = list_serial_ports() if ports is None else ports
    cable = next((p["device"] for p in ports if p["ftdi"]), None)
    if port and _busy(error):
        if sys.platform.startswith("linux") and "permission" in error.lower():
            return f"This user can't open {port}.", "Add yourself to the dialout group, sign out and in, then run the check again."
        if beatwash_running:
            return f"Beatwash is already running and holding {port}.", "Close Beatwash, then run the check again."
        if qlc_running:
            return f"QLC+ is holding {port}.", "Close QLC+, then run the check again."
        return f"Another program is holding {port}.",\
            "Close any other lighting program (QLC+, Beatwash, FreeStyler), then run the check again."
    if port and cable and port != cable:
        known = next((p for p in ports if p["device"] == port), None)
        if known is None:
            what = f"There is no {port}"
        else:
            what = f"{port} isn't the USB-DMX cable" + (f" (it's {known['description']})" if known["description"] else "")
        return f"{what}; the cable is {cable}.", f"Run the check again without --port, or with --port {cable}."
    if cable:
        return f"The cable is {cable} but it didn't open: {error or 'no reason given'}.",\
                "Unplug the cable, wait 3 seconds, plug it into another USB port and run the check again."
    if usb is None:
        usb = ftdi_on_usb()
    if usb:
        if sys.platform == "win32":
            return "The cable is plugged in, but its driver isn't installed, so it has no COM port.",\
                "Install FTDI's VCP driver (Windows Update usually offers it), then unplug and replug the cable."
        return "The cable is plugged in, but no serial port appeared for it.",\
                "Unplug and replug it, or try another USB port or adapter."
    if port and ports and not any(p["device"] == port for p in ports):
        return f"There is no {port}, and no USB-DMX cable on any port.", "Plug the cable in, then run the check again without --port."
    return "No USB-DMX cable found.", \
        "Plug it in (try another USB port). On Windows it shows in Device Manager under Ports (COM & LPT) as USB Serial Port."


class FrameTiming:
    """Each packet's start, break and mark-after-break as the laptop saw them. USB adds
    its own delay, so this is the laptop's side; only a DMX tester or a scope sees the wire."""

    def __init__(self, keep: int = 2400) -> None:
        self._lock = threading.Lock()
        self._keep = keep
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.gaps: deque = deque(maxlen=self._keep)     # start to start, never across a reconnect
            self.breaks: deque = deque(maxlen=self._keep)
            self.mabs: deque = deque(maxlen=self._keep)
            self.frames = 0
            self.late = 0                 # gaps over twice the frame period: a dropped frame
            self.max_gap = 0.0
            self.min_break = float("inf")
            self.min_mab = float("inf")
            self._last: Optional[float] = None

    def mark(self, start: float, break_s: float, mab_s: float, period: float) -> None:
        with self._lock:
            if self._last is not None:
                gap = start - self._last
                self.gaps.append(gap)
                self.max_gap = max(self.max_gap, gap)
                if gap > 2 * period:
                    self.late += 1
            self._last = start
            self.frames += 1
            self.breaks.append(break_s)
            self.mabs.append(mab_s)
            self.min_break = min(self.min_break, break_s)
            self.min_mab = min(self.min_mab, mab_s)

    def gap_after_reconnect(self) -> None:
        """A reconnect is a known gap, not a dropped frame: start the gap count afresh."""
        with self._lock:
            self._last = None

    def summary(self) -> dict:
        with self._lock:
            gaps = list(self.gaps)
            breaks, mabs = list(self.breaks), list(self.mabs)
            out = {"frames": self.frames, "late": self.late, "max_gap_ms": round(self.max_gap * 1000, 1),
                   "min_break_us": round(self.min_break * 1e6) if breaks else None,
                   "min_mab_us": round(self.min_mab * 1e6) if mabs else None}
        if len(gaps) >= 2:
            mean = statistics.fmean(gaps)
            out.update({"fps": round(1 / mean, 1) if mean > 0 else 0.0,
                        "jitter_ms": round(statistics.pstdev(gaps) * 1000, 2),
                        "worst_ms": round(max(abs(g - mean) for g in gaps) * 1000, 2),
                        "median_break_us": round(statistics.median(breaks) * 1e6),
                        "median_mab_us": round(statistics.median(mabs) * 1e6)})
        return out


class OpenDmxOutput(Output):
    kind = "usb-dmx"

    def __init__(self, port: Optional[str] = None, universe: int = 1, rate_hz: float = 40.0,
                 serial_factory=None) -> None:
        super().__init__()
        self.port = port
        self.universe = universe
        self.rate_hz = rate_hz
        self._frame = bytearray(512)
        self._updated = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._serial = None
        self._serial_factory = serial_factory
        self.connected = False
        self.timing = FrameTiming()
        self.lost = 0                     # times the cable went away mid-stream

    # ------------------------------------------------------------------ api
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        windows_fine_timer(True)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="opendmx", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._close()
        windows_fine_timer(False)

    def send(self, frames: Dict[int, bytes]) -> None:
        data = frames.get(self.universe)
        with self._lock:
            self._frame[:] = (data or b"")[:512].ljust(512, b"\x00")
            self._updated = time.monotonic()

    def describe(self) -> dict:
        d = super().describe()
        d.update({"port": self.port, "connected": self.connected, "universe": self.universe})
        return d

    # ------------------------------------------------------------------ io
    def _open(self):
        port = self.port or find_dmx_port()
        if not port:
            raise RuntimeError("No USB-DMX cable found. Is it plugged in?")
        if self._serial_factory:
            ser = self._serial_factory(port)
        else:
            import serial
            ser = serial.serial_for_url(port, baudrate=250000, bytesize=8, parity="N",
                                        stopbits=2, timeout=1, write_timeout=1)
        self.port = port
        return ser

    def _close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
        self._serial = None
        self.connected = False

    def write_frame(self, ser, frame: bytes) -> Tuple[float, float]:
        """One DMX packet: break, mark-after-break, start code + channels. Returns how
        long the break and the mark-after-break were held, in seconds."""
        ser.break_condition = True
        t1 = time.perf_counter()
        while time.perf_counter() - t1 < 0.000120:   # >= 92 us; spun, because sleep rounds up to ~1-15 ms
            pass
        ser.break_condition = False
        t2 = time.perf_counter()
        while time.perf_counter() - t2 < 0.000016:   # >= 12 us mark-after-break
            pass
        t3 = time.perf_counter()
        ser.write(b"\x00" + frame)
        ser.flush()
        return t2 - t1, t3 - t2

    def _run(self) -> None:
        period = 1.0 / self.rate_hz
        raise_thread_priority()
        pacer = Pacer(period, wait=self._stop.wait, stopped=self._stop.is_set)
        while not self._stop.is_set():
            if self._serial is None:
                try:
                    self._serial = self._open()
                    self.connected = True
                    self.stats.last_error = ""
                except Exception as e:
                    self.stats.errors += 1
                    self.stats.last_error = str(e)
                    self.connected = False
                    self._stop.wait(1.0)
                    pacer.reset()
                    continue
            pacer.wait()
            if self._stop.is_set():
                break
            t0 = time.perf_counter()
            with self._lock:
                frame = bytes(self._frame) if time.monotonic() - self._updated <= 0.5 else bytes(512)
            try:
                brk, mab = self.write_frame(self._serial, frame)
                self.stats.mark()
                self.timing.mark(t0, brk, mab, period)
            except Exception as e:  # unplugged mid-show: keep retrying
                self.stats.errors += 1
                self.stats.last_error = f"Lost the USB-DMX cable: {e}"
                self.lost += 1
                self.timing.gap_after_reconnect()
                self._close()
                pacer.reset()
        if self._serial is not None:
            try:
                self.write_frame(self._serial, bytes(512))
            except Exception as e:
                self.stats.errors += 1
                self.stats.last_error = f"Couldn't send the final USB-DMX frame: {e}"
