# PyInstaller build of Beatwash.exe (one folder; Inno Setup wraps it into the installer), and
# on macOS of Beatwash.app (the release workflow wraps it into a .dmg).
# Run from the repository root:  pyinstaller --noconfirm installer/beatwash.spec
import re
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = SPECPATH + "/.."
MAC = sys.platform == "darwin"
VERSION = re.search(r'__version__ = "(.+?)"', open(ROOT + "/beatwash/__init__.py").read())[1]

hidden = (collect_submodules("beatwash") + collect_submodules("uvicorn")
          + collect_submodules("mido.backends") + collect_submodules("websockets") + ["rtmidi"]
          + (collect_submodules("pystray") if sys.platform in ("win32", "darwin") else []))
datas = [(ROOT + "/web", "web"), (ROOT + "/shows", "shows")]
datas += collect_data_files("beatwash", excludes=["**/__pycache__/**"])
datas += collect_data_files("segno")

a = Analysis([ROOT + "/installer/entry.py"], pathex=[ROOT], hiddenimports=hidden, datas=datas,
             excludes=["tkinter", "matplotlib", "pytest"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Beatwash", console=not MAC,
          icon=ROOT + ("/installer/beatwash.icns" if MAC else "/installer/beatwash.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="Beatwash")
if MAC:
    app = BUNDLE(coll, name="Beatwash.app", icon=ROOT + "/installer/beatwash.icns",
                 bundle_identifier="io.github.devtmack.beatwash", version=VERSION,
                 info_plist={
                     "CFBundleShortVersionString": VERSION,
                     "LSMinimumSystemVersion": "12.0",
                     # macOS asks the DJ once for each of these
                     "NSMicrophoneUsageDescription": "Beatwash listens to the music to time the lights.",
                     "NSLocalNetworkUsageDescription": "Beatwash talks to your DJ players and lighting on the local network.",
                 })
