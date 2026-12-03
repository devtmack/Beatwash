# SPDX-License-Identifier: GPL-3.0-or-later
"""Reading one field through a chain, and deciding whether what came back is believable."""

from __future__ import annotations

import struct
from typing import Optional

from .chains import Chain
from .memory import MemoryReadError, ProcessMemory, read_cstr, read_i64
from .tracks import looks_like_anlz

MAX_SAMPLES = 48000 * 3 * 3600     # three hours at 48 kHz
BPM_RANGE = (40.0, 400.0)
TEMPO_FORMATS = {
    "f32": ("f", 1),
    "f64": ("d", 1),
    "i32_x100": ("i", 100),
    "i32_x1000": ("i", 1000),
}


def read_tempo(pm: ProcessMemory, addr: int, encoding: str) -> float:
    fmt, scale = TEMPO_FORMATS[encoding]
    return struct.unpack("<" + fmt, pm.read(addr, struct.calcsize("<" + fmt)))[0] / scale


def read_field(pm: ProcessMemory, chain: Optional[Chain], name: str, tempo_encoding: str = "f32"):
    """The value at the end of a chain, or None if the chain is broken."""
    if chain is None:
        return None
    addr = chain.resolve(pm)
    if addr is None:
        return None
    try:
        if name == "bpm":
            return read_tempo(pm, addr, tempo_encoding)
        if name == "playhead":
            return read_i64(pm, addr)
        if name == "anlz_path":
            return read_cstr(pm, addr)
        if name == "track_info":
            return read_cstr(pm, addr, 200)
        if name == "master":
            return pm.read(addr, 1)[0]
    except MemoryReadError:
        return None
    raise KeyError(name)


def plausible(name: str, value) -> bool:
    if value is None:
        return False
    if name == "bpm":
        return value == 0.0 or BPM_RANGE[0] <= value <= BPM_RANGE[1]
    if name == "playhead":
        return -48000 * 10 <= value <= MAX_SAMPLES     # the playhead can sit a little before 0
    if name == "anlz_path":
        return value == "" or looks_like_anlz(value)
    if name == "track_info":
        return value == "" or (value.isprintable() or "\n" in value) and len(value) < 200
    if name == "master":
        return 0 <= value <= 3
    return False


def bpm_matches(bpm: float, expected: float, tol: float = 0.012) -> bool:
    return expected > 0 and abs(bpm - expected) <= expected * tol
