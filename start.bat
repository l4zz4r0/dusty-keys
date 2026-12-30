@echo off
rem Dusty Keys - Copyright (c) 2026 l4zz4r0. License: GNU AGPL v3 or later (see LICENSE).
rem Avvia Dusty Keys su Windows. Qui si crea solo l'ambiente (.venv): il resto, opzioni comprese,
rem e' in launcher.py.
setlocal
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto run

set PY=
for %%v in (3.12 3.11 3.13) do if not defined PY py -%%v -c "" >nul 2>&1 && set PY=py -%%v
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set PY=python
if not defined PY (
  echo Dusty Keys needs Python 3.11 or newer. To install it:
  echo     winget install Python.Python.3.12
  echo then close this window and start Dusty Keys again.
  pause
  exit /b 1
)
echo Creating the Python environment...
%PY% -m venv .venv
if errorlevel 1 (
  rmdir /s /q .venv 2>nul
  pause
  exit /b 1
)
.venv\Scripts\python -m pip install --upgrade pip

:run
.venv\Scripts\python launcher.py %*
if errorlevel 1 pause
