# SPDX-License-Identifier: GPL-3.0-or-later
"""rekordbox analysis files: read the song structure (phrases) out of ANLZ0000.EXT.

rekordbox's phrase analysis lives in the ``PSSI`` tag. Layout per Deep Symmetry's
crate-digger notes (rekordbox_anlz.ksy). On exported USB media the tag body is XOR
masked; a raw mood value above 20 gives that away, and the mask depends on the
number of entries.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from ..engine.music import Phrase

PSSI_MASK = bytes([0xCB, 0xE1, 0xEE, 0xFA, 0xE5, 0xEE, 0xAD, 0xEE, 0xE9, 0xD2,
                   0xE9, 0xEB, 0xE1, 0xE9, 0xF3, 0xE8, 0xE9, 0xF4, 0xE1])
MOOD = {1: "high", 2: "mid", 3: "low"}

# rekordbox phrase kinds per mood, mapped to Beatwash sections.
HIGH = {1: "intro", 2: "build", 3: "break", 5: "drop", 6: "outro"}          # Intro, Up, Down, Chorus, Outro
MID = {1: "intro", 2: "groove", 3: "groove", 4: "groove", 5: "groove", 6: "groove", 7: "groove",
       8: "break", 9: "drop", 10: "outro"}                                    # Intro, Verse 1-6, Bridge, Chorus, Outro
LOW = {1: "intro", 2: "groove", 3: "groove", 4: "groove", 5: "groove", 6: "groove", 7: "groove",
       8: "break", 9: "drop", 10: "outro"}                                    # Intro, Verse 1/2, Bridge, Chorus, Outro
NAMES_HIGH = {1: "Intro", 2: "Up", 3: "Down", 5: "Chorus", 6: "Outro"}
NAMES_MIDLOW = {1: "Intro", 2: "Verse 1", 3: "Verse 2", 4: "Verse 3", 5: "Verse 4", 6: "Verse 5",
                7: "Verse 6", 8: "Bridge", 9: "Chorus", 10: "Outro"}


@dataclass
class RawPhrase:
    index: int
    beat: int        # 1-based beat number where it starts
    kind: int
    fill: int = 0
    fill_beat: int = 0


@dataclass
class SongStructure:
    mood: str
    end_beat: int
    bank: int
    phrases: List[RawPhrase]


def iter_tags(data: bytes) -> Iterator[Tuple[str, bytes]]:
    if data[:4] != b"PMAI":
        raise ValueError("not a rekordbox analysis file")
    len_header = struct.unpack(">I", data[4:8])[0]
    pos = len_header
    while pos + 12 <= len(data):
        fourcc = data[pos:pos + 4].decode("ascii", "replace")
        len_tag = struct.unpack(">I", data[pos + 8:pos + 12])[0]
        if len_tag < 12:
            break
        yield fourcc, data[pos:pos + len_tag]
        pos += len_tag


def parse_pssi(tag: bytes) -> SongStructure:
    len_header, len_tag, len_entry, n = struct.unpack(">IIIH", tag[4:18])
    body = bytearray(tag)
    raw_mood = struct.unpack(">H", body[18:20])[0]
    if raw_mood > 20:   # exported media: unmask everything after the entry count
        for i in range(18, len(body)):
            body[i] ^= (PSSI_MASK[(i - 18) % len(PSSI_MASK)] + n) & 0xFF
    mood, = struct.unpack(">H", body[18:20])
    end_beat, = struct.unpack(">H", body[26:28])
    bank = body[30]
    phrases = []
    for k in range(n):
        off = len_header + k * len_entry
        e = body[off:off + len_entry]
        if len(e) < 24:
            break
        index, beat, kind = struct.unpack(">HHH", e[0:6])
        fill = e[21]
        fill_beat, = struct.unpack(">H", e[22:24])
        phrases.append(RawPhrase(index, beat, kind, fill, fill_beat))
    return SongStructure(MOOD.get(mood, "low"), end_beat, bank, phrases)


def read_structure(path: Path) -> Optional[SongStructure]:
    data = Path(path).read_bytes()
    for fourcc, tag in iter_tags(data):
        if fourcc == "PSSI":
            return parse_pssi(tag)
    return None


def read_waveform(path: Path) -> Optional[bytes]:
    """The detail waveform (PWV3): 150 entries a second, one byte each, height in the low
    5 bits (0..31) and whiteness (high-frequency content) in the top 3. None if absent."""
    data = Path(path).read_bytes()
    for fourcc, tag in iter_tags(data):
        if fourcc == "PWV3" and len(tag) >= 24:
            len_header = struct.unpack(">I", tag[4:8])[0]
            n = struct.unpack(">I", tag[16:20])[0]
            return bytes(tag[len_header:len_header + n])
    return None


def build_pwv3(entries: bytes) -> bytes:
    return b"PWV3" + struct.pack(">IIIII", 24, 24 + len(entries), 1, len(entries), 0x00960000) + entries


def to_phrases(s: SongStructure, build_bars: int = 8) -> List[Phrase]:
    """Beatwash phrases (0-based beats). The stretch right before a drop becomes a build
    when rekordbox didn't mark one (mid/low mood tracks have no "Up" phrase)."""
    table = HIGH if s.mood == "high" else (MID if s.mood == "mid" else LOW)
    raw = sorted(s.phrases, key=lambda p: p.beat)
    out: List[Phrase] = []
    for i, p in enumerate(raw):
        start = p.beat - 1
        end = (raw[i + 1].beat - 1) if i + 1 < len(raw) else max(start + 4, s.end_beat - 1)
        section = table.get(p.kind, "groove")
        fill = float(p.fill_beat - 1) if p.fill and start < p.fill_beat - 1 < end else None
        if out and out[-1].section == section:
            out[-1].beats = end - out[-1].start_beat
            out[-1].fill_start = fill          # only the fill into whatever comes next matters
        else:
            out.append(Phrase(section, float(start), float(end - start), fill))
    # carve builds
    result: List[Phrase] = []
    for i, ph in enumerate(out):
        nxt = out[i + 1] if i + 1 < len(out) else None
        if nxt and nxt.section == "drop" and ph.section in ("groove", "break", "intro") \
                and ph.beats > build_bars * 4 + 16:
            head = Phrase(ph.section, ph.start_beat, ph.beats - build_bars * 4)
            tail = Phrase("build", ph.start_beat + head.beats, build_bars * 4.0, ph.fill_start)
            result += [head, tail]
        else:
            result.append(ph)
    return result


def phrase_names(s: SongStructure) -> List[str]:
    names = NAMES_HIGH if s.mood == "high" else NAMES_MIDLOW
    return [names.get(p.kind, f"Phrase {p.kind}") for p in s.phrases]


# ----------------------------------------------------------------------- writing (tests, simulator)
def build_pssi(mood: str, end_beat: int, phrases: List[tuple], masked: bool = True) -> bytes:
    """A PSSI tag. ``phrases`` is [(start_beat_1_based, kind), ...] or
    [(start, kind, fill_beat_1_based), ...] with 0 for no fill."""
    mood_n = {v: k for k, v in MOOD.items()}[mood]
    n = len(phrases)
    body = bytearray(struct.pack(">HHHHHHBB", mood_n, 0, 0, 0, end_beat, 0, 0, 0))   # 14 bytes -> offset 32
    for i, ph in enumerate(phrases, start=1):
        beat, kind = ph[0], ph[1]
        fill_beat = ph[2] if len(ph) > 2 else 0
        e = bytearray(24)
        struct.pack_into(">HHH", e, 0, i, beat, kind)
        if fill_beat:
            e[21] = 1
            struct.pack_into(">H", e, 22, fill_beat)
        body += e
    header = b"PSSI" + struct.pack(">IIIH", 32, 32 + n * 24, 24, n)
    tag = bytearray(header + body)
    if masked:
        for i in range(18, len(tag)):
            tag[i] ^= (PSSI_MASK[(i - 18) % len(PSSI_MASK)] + n) & 0xFF
    return bytes(tag)


def build_anlz(tags: List[bytes]) -> bytes:
    body = b"".join(tags)
    return b"PMAI" + struct.pack(">II", 28, 28 + len(body)) + b"\x00" * 16 + body


# ----------------------------------------------------------------------- beat grid and song path
# PQTZ (beat grid) and PPTH (song path) per Deep Symmetry's crate-digger notes. rekordbox
# desktop's own ANLZ0000.DAT carries both, so the rekordbox reader can find beats and the
# audio file without the encrypted library database.

@dataclass
class GridBeat:
    beat_in_bar: int     # 1..4
    bpm: float           # tempo at this beat
    seconds: float       # time of the beat in the track


def parse_pqtz(tag: bytes) -> List[GridBeat]:
    len_header = struct.unpack(">I", tag[4:8])[0]
    n = struct.unpack(">I", tag[20:24])[0]
    beats = []
    for k in range(n):
        off = len_header + k * 8
        if off + 8 > len(tag):
            break
        number, tempo, ms = struct.unpack(">HHI", tag[off:off + 8])
        beats.append(GridBeat(number, tempo / 100.0, ms / 1000.0))
    return beats


def parse_ppth(tag: bytes) -> str:
    len_header = struct.unpack(">I", tag[4:8])[0]
    n = struct.unpack(">I", tag[12:16])[0]
    return tag[len_header:len_header + n].decode("utf-16-be", "replace").rstrip("\x00")


def read_grid(path: Path) -> List[GridBeat]:
    for fourcc, tag in iter_tags(Path(path).read_bytes()):
        if fourcc == "PQTZ":
            return parse_pqtz(tag)
    return []


def read_song_path(path: Path) -> str:
    for fourcc, tag in iter_tags(Path(path).read_bytes()):
        if fourcc == "PPTH":
            return parse_ppth(tag)
    return ""


def build_pqtz(beats: List[Tuple[int, float, float]]) -> bytes:
    """[(beat_in_bar, bpm, seconds), ...] -> PQTZ tag."""
    body = b"".join(struct.pack(">HHI", b, round(bpm * 100), round(s * 1000)) for b, bpm, s in beats)
    return b"PQTZ" + struct.pack(">IIIII", 24, 24 + len(body), 0, 0x80000, len(beats)) + body


def build_ppth(song_path: str) -> bytes:
    raw = (song_path + "\x00").encode("utf-16-be")
    return b"PPTH" + struct.pack(">III", 16, 16 + len(raw), len(raw)) + raw
