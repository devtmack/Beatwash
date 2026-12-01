@echo off
rem Beatwash with the USB-DMX cable. Finds the cable's COM port by itself.
rem To pick the port: run_beatwash.bat --port COM4
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -e .
)
.venv\Scripts\python -m beatwash %*
