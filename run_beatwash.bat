@echo off
rem Beatwash with the USB-DMX cable. Finds the cable's COM port by itself.
rem To pick the port: run_beatwash.bat --port COM4
rem If Beatwash ever crashes it starts again by itself after 3 seconds.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || python -m venv .venv
)
rem Install, and install again whenever the dependencies change after an update.
fc /b pyproject.toml .venv\installed-pyproject.toml >nul 2>&1 || (
  .venv\Scripts\python -m pip install -e . && copy /y pyproject.toml .venv\installed-pyproject.toml >nul
)
set EXTRA=
:again
.venv\Scripts\python -m beatwash %EXTRA% %*
if %ERRORLEVEL%==0 goto :eof
if %ERRORLEVEL%==3 goto :eof
echo Beatwash stopped unexpectedly (code %ERRORLEVEL%). Restarting in 3 seconds. Close this window to stop.
timeout /t 3 /nobreak >nul
set EXTRA=--no-browser
goto again
