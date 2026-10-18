@echo off
title Vendor Gate
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Install Python 3.12 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during installation.
  pause
  exit /b 1
)

if not exist .venv (
  echo First run: setting up, please wait...
  py -3 -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -q --disable-pip-version-check -r requirements.txt

if not exist config.ini (
  copy config.example.ini config.ini >nul
  echo.
  echo config.ini created. Opening it now - enter BOTH terminals' IP and password, save, close Notepad.
  notepad config.ini
)

if "%1"=="check" (
  python check_terminal.py
  pause
  exit /b
)

python app.py --open
pause
