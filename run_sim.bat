@echo off
rem Beatwash with no cable: simulated output only. Opens the control page.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -e .
)
.venv\Scripts\python -m beatwash --sim %*
