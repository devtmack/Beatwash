# SPDX-License-Identifier: GPL-3.0-or-later
"""Colors from the track's musical key.

Keys go round the Camelot wheel (1A..12A minor, 1B..12B major), where neighbours mix
well. Mapping wheel position to hue means a harmonic mix drifts to a neighbouring
color instead of jumping, so the room's color follows the DJ's key changes.
Minor keys get deeper, fully saturated colors, major keys lighter ones.
"""

from __future__ import annotations

import colorsys
import re
from typing import List, Optional, Tuple

RGB = Tuple[float, float, float]

_MINOR = {"G#": 1, "AB": 1, "D#": 2, "EB": 2, "A#": 3, "BB": 3, "F": 4, "C": 5, "G": 6, "D": 7,
          "A": 8, "E": 9, "B": 10, "F#": 11, "GB": 11, "C#": 12, "DB": 12}
_MAJOR = {"B": 1, "CB": 1, "F#": 2, "GB": 2, "C#": 3, "DB": 3, "G#": 4, "AB": 4, "D#": 5, "EB": 5,
          "A#": 6, "BB": 6, "F": 7, "C": 8, "G": 9, "D": 10, "A": 11, "E": 12}


def camelot(key: str) -> Optional[Tuple[int, str]]:
    """'8A', '08A', 'Am', 'A min', 'F#m', 'Dbmaj', 'C' -> (number, 'A' or 'B')."""
    if not key:
        return None
    k = key.strip().upper().replace("♯", "#").replace("♭", "B")
    m = re.fullmatch(r"0?(\d{1,2})\s*([AB])", k)
    if m:
        n = int(m.group(1))
        return (n, m.group(2)) if 1 <= n <= 12 else None
    m = re.fullmatch(r"([A-G])([#B]?)\s*(M|MIN|MINOR|MAJ|MAJOR)?", k)
    if not m:
        return None
    note = m.group(1) + m.group(2)
    minor = m.group(3) in ("M", "MIN", "MINOR")
    # "AM" is ambiguous after upper-casing ("Am" vs "AM"); rekordbox writes minor as "m".
    if m.group(3) == "M" and key.strip()[-1] == "M" and not key.strip().upper().endswith("MAJ"):
        minor = key.strip()[-1] == "m"
    table = _MINOR if minor else _MAJOR
    num = table.get(note)
    return (num, "A" if minor else "B") if num else None


def key_palette(key: str) -> Optional[List[RGB]]:
    c = camelot(key)
    if not c:
        return None
    n, mode = c
    h = (n - 1) / 12.0
    hsv = colorsys.hsv_to_rgb
    if mode == "A":
        return [hsv(h, 1.0, 1.0), hsv((h + 0.07) % 1, 0.95, 1.0), hsv((h - 0.11) % 1, 1.0, 0.9)]
    return [hsv(h, 0.8, 1.0), hsv((h + 0.09) % 1, 0.5, 1.0), hsv((h - 0.08) % 1, 0.9, 1.0)]
