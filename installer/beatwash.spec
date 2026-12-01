# PyInstaller build of Beatwash.exe (one folder; Inno Setup wraps it into the installer).
# Run from the repository root:  pyinstaller --noconfirm installer/beatwash.spec
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = SPECPATH + "/.."

hidden = (collect_submodules("beatwash") + collect_submodules("uvicorn")
          + collect_submodules("mido.backends") + collect_submodules("websockets") + ["rtmidi"])
datas = [(ROOT + "/web", "web"), (ROOT + "/shows", "shows")]
datas += collect_data_files("beatwash", excludes=["**/__pycache__/**"])
datas += collect_data_files("segno")

a = Analysis([ROOT + "/installer/entry.py"], pathex=[ROOT], hiddenimports=hidden, datas=datas,
             excludes=["tkinter", "matplotlib", "pytest"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Beatwash", console=True,
          icon=ROOT + "/installer/beatwash.ico")
coll = COLLECT(exe, a.binaries, a.datas, name="Beatwash")
