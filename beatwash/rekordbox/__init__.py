# SPDX-License-Identifier: GPL-3.0-or-later
"""Follow rekordbox desktop on this computer: a read-only, self-updating memory reader.

``RekordboxReader`` (reader.py) is the engine; ``RekordboxMusic`` (source.py) plugs it into
Beatwash as the "rekordbox" music source; ``outputs.py`` sends OSC and Ableton Link. See
``discover.py`` for how it learns offsets for a rekordbox build it hasn't seen.
"""

from .reader import NOTICE, DeckReading, RekordboxReader

__all__ = ["NOTICE", "DeckReading", "RekordboxReader"]
