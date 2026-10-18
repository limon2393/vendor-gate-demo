@echo off
rem Runs Vendor Gate in the background (used by the scheduled task). Restarts it if it ever stops.
cd /d "%~dp0"
if not exist logs mkdir logs
:loop
echo %date% %time% starting Vendor Gate >> logs\app.log
".venv\Scripts\python.exe" app.py >> logs\app.log 2>&1
echo %date% %time% Vendor Gate stopped - restarting in 10 seconds >> logs\app.log
ping -n 11 127.0.0.1 >nul
goto loop
