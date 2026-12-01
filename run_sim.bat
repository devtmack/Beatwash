@echo off
rem Beatwash with no cable: simulated output only. Opens the control page.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
)
rem Install, and install again whenever the dependencies change after an update.
fc /b pyproject.toml .venv\installed-pyproject.toml >nul 2>&1 || (
  .venv\Scripts\python -m pip install -e . && copy /y pyproject.toml .venv\installed-pyproject.toml >nul
)
.venv\Scripts\python -m beatwash --sim %*
