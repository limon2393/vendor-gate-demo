@echo off
rem Stop Vendor Gate and remove the background tasks. Data, photos and backups are NOT deleted.
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  echo Please right-click uninstall_service.bat and choose "Run as administrator".
  pause
  exit /b 1
)
call restart_service.bat stop
schtasks /delete /tn "VendorGate" /f >nul 2>&1
schtasks /delete /tn "VendorGate Backup" /f >nul 2>&1
netsh advfirewall firewall delete rule name="Vendor Gate" >nul 2>&1
echo Background tasks removed. The data folder was not touched.
pause
