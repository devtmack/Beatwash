@echo off
rem Thursday hardware check: cable, every light, XDJ-XZ link and sound input.
rem Asks yes/no questions while you look at the lights, then saves a report.
rem Close Beatwash first (the cable can only be used by one program at a time).
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -e .
)
.venv\Scripts\python -m beatwash.check %*
echo.
pause
