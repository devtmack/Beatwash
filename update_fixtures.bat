@echo off
rem Refreshes the built-in fixture library from Open Fixture Library and QLC+.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -e .
)
.venv\Scripts\python -m beatwash.catalog.build %*
pause
