# Third-party notices

Beatwash is free software under the GNU General Public License, version 3 or (at your
option) any later version. See `LICENSE`. It will always be free and open source.

It includes, adapts or learned from the work below. Each keeps its own licence, and
where a licence asks for its text to travel with the code, that text is next to the
files it covers.

## Code and data shipped with Beatwash

| What | Where | Licence | Notes |
| --- | --- | --- | --- |
| [python-prodj-link](https://github.com/flesniak/python-prodj-link) (Florian Esser) | `beatwash/xdj/vendor/prodj` | Apache-2.0 (`beatwash/xdj/vendor/LICENSE`) | Vendored and modified. Changes listed in `beatwash/xdj/vendor/MODIFICATIONS.md`. |
| [Open Fixture Library](https://github.com/OpenLightingProject/open-fixture-library) (Florian & Felix Edelmann and contributors) | `beatwash/catalog/fixtures.json.gz` | MIT (`beatwash/catalog/LICENSE-OFL.txt`) | Fixture data converted to Beatwash's profile format. See `beatwash/catalog/NOTICE.md`. |
| [QLC+ fixture definitions](https://github.com/mcallegari/qlcplus) (Massimo Callegari, Heikki Junnila and contributors) | `beatwash/catalog/fixtures.json.gz` | Apache-2.0 (`beatwash/catalog/LICENSE-QLCPLUS.txt`) | Converted (modified) from the `.qxf` files. |
| [QLC+ RGB scripts](https://github.com/mcallegari/qlcplus/tree/master/resources/rgbscripts) (Branson Matheson) | `beatwash/engine/pixels.py` (ripple, meteor, twinkle, fire, aurora) | Apache-2.0 (`beatwash/catalog/LICENSE-QLCPLUS.txt`) | The maths of `ripple.js`, `meteor.js`, `twinklefox.js`, `fire.js` and `aurora.js`, ported to Python on stage positions and modified. Each port keeps the script's header and a note of what changed. |
| [three.js](https://github.com/mrdoob/three.js) r170 (three.js authors) | `web/vendor/three` | MIT (`web/vendor/three/LICENSE`) | Stage view. Unmodified subset. |
| [rkbx_wave](https://github.com/mrmilbe/rkbx_wave) (mrmilbe) and [rkbx_link](https://github.com/grufkork/rkbx_link) (grufkork) | `beatwash/rekordbox/data/rkbx_wave_offsets` | MIT (`beatwash/rekordbox/data/LICENSE-rkbx_wave.txt`); the 7.2.2 block is also in rkbx_link's GPL-3.0 repository | Published offsets for rekordbox 7.2.2 and 7.2.14, used only as starting hints and checked live. Unmodified. |
| [QLC+ icons](https://github.com/mcallegari/qlcplus/tree/master/resources/icons/svg) (Massimo Callegari and contributors) | `web/icons/qlc/` | Apache-2.0 (`web/icons/qlc/LICENSE.txt`, `NOTICE.txt`) | The interface icons. Unmodified SVGs. |
| [Font Awesome Free 7](https://fontawesome.com) (Fonticons, Inc.) | `web/icons/fa/`, and four glyphs inlined in `web/tokens.css` | Icons CC BY 4.0 (`web/icons/fa/NOTICE.txt`) | Check, chevron, caret and octagon, as QLC+ 5 draws its controls. Only the fill colour changed. |
| [Roboto Condensed](https://fonts.google.com/specimen/Roboto+Condensed) (Google) | `web/fonts/roboto-condensed-*.woff2` | SIL Open Font License 1.1 (`web/fonts/OFL.txt`) | QLC+ 5's interface face. Unmodified, subset to WOFF2. |

## Projects Beatwash's own code builds on

| Project | Licence | What came from it |
| --- | --- | --- |
| [foursight](https://github.com/devtmack/foursight) (Tyler Mack) | MIT | The Pro DJ Link reader behind `beatwash/xdj/link.py`, beat-window playhead smoothing, ANLZ reading. Same author. |
| [rkbx_wave](https://github.com/mrmilbe/rkbx_wave) (mrmilbe) | MIT | foursight is a fork of it. Its rekordbox memory reader and ANLZ code are the basis for reading rekordbox desktop. |
| [rkbx_link](https://github.com/grufkork/rkbx_link) (grufkork) | GPL-3.0 | The offsets-file format, the set of values read (master deck, tempo, playhead, track info, ANLZ path) and the OSC message layout `beatwash/rekordbox/outputs.py` follows. Its licensed per-version offsets are **not** included and must never be (their licence forbids redistribution); Beatwash learns offsets for new versions itself (`beatwash/rekordbox/discover.py`). |
| [QLC+](https://github.com/mcallegari/qlcplus) 5 (Massimo Callegari and contributors) | Apache-2.0 | The design system: colours, sizes, fonts and widget states read from its QML (`UISettings.qml` and its widgets). No code is copied. See `DESIGN.md`. |
| [freedj-3000](https://github.com/audiodestrukt/freedj-3000) (audiodestrukt) | GPL-2.0 | The earlier design system: colours, sizes and key shapes measured from its touch skin. No code was copied, and none of it remains. |
| [Pabst-DJ-Lighting](https://github.com/houseworthe/Pabst-DJ-Lighting) (houseworthe) | MIT | Ideas only, including answering the XDJ's "rekordbox hello" pings. |
| [Deep Symmetry's Pro DJ Link and ANLZ research](https://djl-analysis.deepsymmetry.org/) | (documentation) | Packet and analysis-file formats. |

## Python packages in the Windows installer and Mac app

The installer and the Mac app bundle Python (PSF License) and these packages, each under its own licence:
fastapi (MIT), starlette (BSD-3-Clause), pydantic and pydantic-core (MIT), uvicorn
(BSD-3-Clause), websockets (BSD-3-Clause), h11 (MIT), anyio (MIT), sniffio (MIT or
Apache-2.0), idna (BSD-3-Clause), click (BSD-3-Clause), typing-extensions (PSF-2.0),
annotated-types (MIT), pyserial (BSD-3-Clause), numpy (BSD-3-Clause and others, see its
wheel), sounddevice (MIT, with PortAudio, MIT), cffi (MIT-0), pycparser (BSD-3-Clause),
construct (MIT), psutil (BSD-3-Clause), segno (BSD-3-Clause), zeroconf (LGPL-2.1-or-later),
ifaddr (MIT), mido (MIT), python-rtmidi (MIT, with RtMidi), packaging (Apache-2.0 or
BSD-2-Clause), pystray (LGPL-3.0-or-later), Pillow (MIT-CMU), and on macOS pyobjc
(MIT). Their licence files ship inside the installed `_internal` folder.

The apps are built with PyInstaller, whose bootloader is GPL-2.0-or-later with an exception
that allows it in any program, and the Windows installer with Inno Setup (Inno Setup
License). Neither changes Beatwash's licence.

The optional `link` extra (`aalink`, GPL-3.0, for Ableton Link) is not included in the
installer or the Mac app.
