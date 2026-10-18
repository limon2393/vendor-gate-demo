@echo off
rem Restart Vendor Gate (e.g. after editing config.ini or updating the files). Run as Administrator.
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  echo Please right-click restart_service.bat and choose "Run as administrator".
  pause
  exit /b 1
)
schtasks /end /tn "VendorGate" >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_server.bat*' -or ($_.Name -eq 'python.exe' -and $_.CommandLine -like '*app.py*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
ping -n 3 127.0.0.1 >nul
if "%1"=="stop" (
  echo Vendor Gate stopped.
  exit /b
)
schtasks /run /tn "VendorGate" >nul
echo Vendor Gate restarted.
pause
