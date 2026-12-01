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

import sys
import threading
import time
from typing import Dict, List, Optional

from .base import Output, windows_fine_timer

FTDI_VID = 0x0403


def list_serial_ports() -> List[dict]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out = []
    for p in list_ports.comports():
        if sys.platform == "darwin" and p.device.startswith("/dev/tty."):
            continue        # macOS lists each port twice; /dev/tty.* waits for carrier on open, use cu.*
        out.append({"device": p.device, "description": p.description or "",
                    "ftdi": p.vid == FTDI_VID, "serial": p.serial_number or ""})
    out.sort(key=lambda p: (not p["ftdi"], p["device"]))
    return out


def find_dmx_port() -> Optional[str]:
    ports = [p for p in list_serial_ports() if p["ftdi"]]
    return ports[0]["device"] if ports else None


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

    def write_frame(self, ser, frame: bytes) -> None:
        """One DMX packet: break, mark-after-break, start code + channels."""
        ser.break_condition = True
        time.sleep(0.0002)                 # >= 88 us; Windows may round this up to ~1 ms
        ser.break_condition = False
        t = time.perf_counter()
        while time.perf_counter() - t < 0.000012:   # >= 8 us mark-after-break
            pass
        ser.write(b"\x00" + frame)
        ser.flush()

    def _run(self) -> None:
        period = 1.0 / self.rate_hz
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
                    continue
            t0 = time.perf_counter()
            with self._lock:
                frame = bytes(self._frame) if time.monotonic() - self._updated <= 0.5 else bytes(512)
            try:
                self.write_frame(self._serial, frame)
                self.stats.mark()
            except Exception as e:  # unplugged mid-show: keep retrying
                self.stats.errors += 1
                self.stats.last_error = f"Lost the USB-DMX cable: {e}"
                self._close()
                continue
            left = period - (time.perf_counter() - t0)
            if left > 0:
                self._stop.wait(left)
        if self._serial is not None:
            try:
                self.write_frame(self._serial, bytes(512))
            except Exception as e:
                self.stats.errors += 1
                self.stats.last_error = f"Couldn't send the final USB-DMX frame: {e}"
