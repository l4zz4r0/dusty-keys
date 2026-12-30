@echo off
rem Dusty Keys - Copyright (c) 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).
rem Avvia Dusty Keys. "start.bat --now" salta il menu dei motori.
cd /d %~dp0
if not exist .venv\Scripts\python.exe (
  echo Creating the Python environment...
  py -3.12 -m venv .venv 2>nul || python -m venv .venv || exit /b 1
  .venv\Scripts\python -m pip install --upgrade pip
)
for /f %%h in ('certutil -hashfile requirements.txt MD5 ^| findstr /v ":"') do set HASH=%%h
set OLD=
if exist .venv\.req_hash set /p OLD=<.venv\.req_hash
if not "%OLD%"=="%HASH%" (
  echo Installing the base dependencies...
  .venv\Scripts\python -m pip install -r requirements.txt || exit /b 1
  echo %HASH%>.venv\.req_hash
)
rem yt-dlp: YouTube cambia spesso, una volta a settimana si aggiorna da solo
powershell -NoProfile -Command "if ((Test-Path .venv\.ytdlp_check) -and (((Get-Date) - (Get-Item .venv\.ytdlp_check).LastWriteTime).TotalDays -lt 7)) { exit 0 } else { exit 1 }"
if errorlevel 1 (
  echo Checking for yt-dlp updates ^(once a week^)...
  .venv\Scripts\python -m pip install -q --timeout 15 --retries 1 -U "yt-dlp[default]" && (echo ok>.venv\.ytdlp_check) || echo yt-dlp update failed ^(no network?^): it will be retried next time you start the app.
)
rem Deno: serve a yt-dlp per scaricare da YouTube
where deno >nul 2>&1 || (
  echo.
  echo Warning: Deno is missing. yt-dlp needs it to download from YouTube. To install it:
  echo     winget install DenoLand.Deno
  echo then restart Dusty Keys. The app works without Deno, but YouTube downloads may fail.
  echo.
)
set PATH=%~dp0.venv\Scripts;%PATH%
if not "%1"=="--now" (
  .venv\Scripts\python engines.py menu || exit /b 0
)
.venv\Scripts\python app.py
