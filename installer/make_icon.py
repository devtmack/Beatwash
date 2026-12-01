# SPDX-License-Identifier: GPL-3.0-or-later
"""Build installer/beatwash.ico (Windows) and beatwash.icns (macOS) from the app icon (needs
Pillow). Run by the release workflow."""
from pathlib import Path

from PIL import Image

root = Path(__file__).resolve().parent.parent
img = Image.open(root / "web" / "icon-512.png").convert("RGBA")
img.save(root / "installer" / "beatwash.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
img.save(root / "installer" / "beatwash.icns")
