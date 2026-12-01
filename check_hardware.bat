@echo off
rem Hardware check: cable, DMX timing, every light, replug, a 10-minute soak, XDJ-XZ
rem link and sound input, in the order of HARDWARE_BRINGUP.md. Asks yes/no questions
rem while you look at the lights, then saves a report with the pass/fail table.
rem Close Beatwash and QLC+ first (only one program can use the cable at a time).
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
)
rem Install, and install again whenever the dependencies change after an update.
fc /b pyproject.toml .venv\installed-pyproject.toml >nul 2>&1 || (
  .venv\Scripts\python -m pip install -e . && copy /y pyproject.toml .venv\installed-pyproject.toml >nul
)
.venv\Scripts\python -m beatwash.check %*
echo.
pause
