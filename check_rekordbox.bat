@echo off
rem Follow rekordbox on this laptop and print what Beatwash reads from it.
rem Open rekordbox, load a track and press play. The first time on a new rekordbox
rem version Beatwash learns it while the track plays (a few seconds), then remembers it.
rem Reads rekordbox's memory read-only. Ctrl+C stops it and saves a report.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
)
fc /b pyproject.toml .venv\installed-pyproject.toml >nul 2>&1 || (
  .venv\Scripts\python -m pip install -e . && copy /y pyproject.toml .venv\installed-pyproject.toml >nul
)
.venv\Scripts\python -m beatwash.rekordbox %*
echo.
pause
