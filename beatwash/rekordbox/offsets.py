# SPDX-License-Identifier: GPL-3.0-or-later
"""Offset tables: which chain finds which value, per rekordbox build.

A table is found once per rekordbox build and cached in ``<data dir>/offsets/`` as
``<version>-<exe hash>.json``. Starting hints come from the open-source rkbx_wave project
(MIT, ``data/rkbx_wave_offsets``); Beatwash never ships or loads anyone's licensed offsets.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .chains import Chain
from .probe import TEMPO_FORMATS

DECK_FIELDS = ("bpm", "playhead", "anlz_path")
OPTIONAL_FIELDS = ("track_info",)
KINDS = {"bpm": "f32", "playhead": "i64", "anlz_path": "cstr", "track_info": "cstr", "master": "u8"}
SEED_FILE = Path(__file__).parent / "data" / "rkbx_wave_offsets"
TABLE_FORMAT = 1
MAX_MASTER_CHAINS = 4        # the master chain plus up to three alternates


@dataclass
class OffsetTable:
    version: str = ""
    build: str = ""
    decks: List[Dict[str, Chain]] = field(default_factory=list)   # index 0 = deck 1
    master: Optional[Chain] = None
    master_alts: List[Chain] = field(default_factory=list)   # other chains that also tracked the master
    sample_rate: float = 44100.0
    origin: str = ""             # seed | cache | adapted | discovered
    confirmed: bool = False      # passed live cross-checks on this build
    deck_numbers_assumed: bool = False
    learned_at: float = 0.0
    tempo_encoding: str = "f32"

    def master_chains(self) -> List[Chain]:
        """The master chain first, then the alternates, without repeats."""
        return list(dict.fromkeys(([self.master] if self.master else []) + list(self.master_alts)))

    def set_master_chains(self, chains: List[Chain]) -> None:
        chains = list(dict.fromkeys(chains))[:MAX_MASTER_CHAINS]
        self.master = chains[0] if chains else None
        self.master_alts = chains[1:]

    def chain(self, deck: int, name: str) -> Optional[Chain]:
        if 0 <= deck < len(self.decks):
            return self.decks[deck].get(name)
        return None

    def complete(self) -> bool:
        return bool(self.decks) and all(all(f in d for f in DECK_FIELDS) for d in self.decks[:1])

    def to_json(self) -> dict:
        return {
            "format": TABLE_FORMAT, "version": self.version, "build": self.build,
            "sample_rate": self.sample_rate, "tempo_encoding": self.tempo_encoding, "origin": self.origin, "confirmed": self.confirmed,
            "deck_numbers_assumed": self.deck_numbers_assumed, "learned_at": self.learned_at,
            "master": self.master.text() if self.master else None,
            "master_alts": [c.text() for c in self.master_alts],
            "decks": [{k: c.text() for k, c in d.items()} for d in self.decks],
        }

    @staticmethod
    def from_json(d: dict) -> "OffsetTable":
        encoding = d.get("tempo_encoding", "f32")
        if not isinstance(encoding, str) or encoding not in TEMPO_FORMATS:
            raise ValueError("unknown tempo encoding")
        return OffsetTable(
            version=d.get("version", ""), build=d.get("build", ""),
            tempo_encoding=encoding,
            sample_rate=float(d.get("sample_rate", 44100.0)), origin=d.get("origin", "cache"),
            confirmed=bool(d.get("confirmed")), deck_numbers_assumed=bool(d.get("deck_numbers_assumed")),
            learned_at=float(d.get("learned_at", 0.0)),
            master=Chain.parse(d["master"]) if d.get("master") else None,
            master_alts=[Chain.parse(c) for c in d.get("master_alts") or []],
            decks=[{k: Chain.parse(v) for k, v in deck.items() if k in DECK_FIELDS + OPTIONAL_FIELDS} for deck in d.get("decks", [])],
        )


# --------------------------------------------------------------------------- rkbx_wave format
def _blocks(text: str) -> List[List[str]]:
    blocks: List[List[str]] = []
    cur: List[str] = []
    empty = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            empty += 1
            if empty >= 2 and cur:
                blocks.append(cur)
                cur = []
            continue
        empty = 0
        if not line.startswith("#"):
            cur.append(line)
    if cur:
        blocks.append(cur)
    return blocks


def parse_rkbx_wave(text: str) -> List[OffsetTable]:
    """Version blocks: version, master deck chain, then per deck: bpm, sample position,
    track info text, ANLZ path (the layout rkbx_link and rkbx_wave use)."""
    tables = []
    for block in _blocks(text):
        if len(block) < 6:
            continue
        rest = block[2:]
        decks = []
        for i in range(0, len(rest) - 3, 4):
            decks.append({"bpm": Chain.parse(rest[i]), "playhead": Chain.parse(rest[i + 1]),
                          "track_info": Chain.parse(rest[i + 2]), "anlz_path": Chain.parse(rest[i + 3])})
        tables.append(OffsetTable(version=block[0], master=Chain.parse(block[1]), decks=decks, origin="seed"))
    return tables


def load_seeds() -> List[OffsetTable]:
    try:
        return parse_rkbx_wave(SEED_FILE.read_text(encoding="utf-8"))
    except OSError:
        return []


# --------------------------------------------------------------------------- builds
def version_key(v: str) -> tuple:
    out = []
    for p in v.split("."):
        try:
            out.append(int(p))
        except ValueError:
            out.append(0)
    return tuple(out)


def same_release(a: str, b: str) -> bool:
    """7.2.14.0 and 7.2.14 are the same release."""
    ka, kb = version_key(a), version_key(b)
    n = min(len(ka), len(kb), 3)
    return n >= 3 and ka[:n] == kb[:n]


def exe_version(exe_path: str) -> str:
    """The Windows file version of an executable, '' when unknown."""
    if sys.platform != "win32" or not exe_path:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(exe_path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(exe_path, 0, size, buf):
            return ""
        ptr, n = ctypes.c_void_p(), ctypes.c_uint()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(n)):
            return ""
        words = ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD * 4)).contents
        ms, ls = words[2], words[3]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return ""


def build_id(exe_path: str, version: str = "") -> str:
    """Version plus a hash of the executable: two builds with one version string still
    get separate tables."""
    h = hashlib.sha256()
    try:
        with open(exe_path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()[:16]
    except OSError:
        digest = "nohash"
    return f"{version or 'unknown'}-{digest}"


class OffsetStore:
    """Cached tables in ``<data dir>/offsets``. Only tables Beatwash learned or confirmed
    itself are written here."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def _path(self, build: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in build)
        return self.folder / f"{safe}.json"

    def load(self, build: str) -> Optional[OffsetTable]:
        p = self._path(build)
        try:
            t = OffsetTable.from_json(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError):
            return None
        t.origin = "cache"
        return t

    def save(self, table: OffsetTable) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        table.learned_at = table.learned_at or time.time()
        p = self._path(table.build)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(table.to_json(), indent=2), encoding="utf-8")
        tmp.replace(p)
        return p

    def forget(self, build: str) -> None:
        try:
            self._path(build).unlink()
        except OSError:
            pass

    def all(self) -> List[OffsetTable]:
        out = []
        for p in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            try:
                out.append(OffsetTable.from_json(json.loads(p.read_text(encoding="utf-8"))))
            except (OSError, ValueError, KeyError):
                continue
        return out

    def hints(self, version: str) -> List[OffsetTable]:
        """Tables from other builds, best guess first: the same release, then the nearest
        version. Used as starting points to adapt from."""
        tables = [t for t in self.all() if t.confirmed] + load_seeds()
        want = version_key(version) if version else ()

        def rank(t: OffsetTable):
            exact = 0 if version and same_release(t.version, version) else 1
            dist = tuple(abs(a - b) for a, b in zip(version_key(t.version), want)) if want else ()
            return (exact, dist, -t.learned_at)
        return sorted(tables, key=rank)
