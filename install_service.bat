@echo off
rem Install Vendor Gate as a background service on this server (run once, as Administrator).
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  echo Please right-click install_service.bat and choose "Run as administrator".
  pause
  exit /b 1
)

if not exist config.ini (
  echo config.ini not found. Run start.bat once first to create and fill it in.
  pause
  exit /b 1
)

if not exist .venv (
  echo Setting up Python environment...
  py -3 -m venv .venv || (echo Python not found - install Python 3.12 for all users first. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt

echo Creating background task "VendorGate" (starts with Windows, no login needed)...
schtasks /create /tn "VendorGate" /tr "\"%~dp0run_server.bat\"" /sc onstart /ru SYSTEM /rl highest /f >nul

echo Creating nightly backup task "VendorGate Backup" (23:30)...
schtasks /create /tn "VendorGate Backup" /tr "\"%~dp0.venv\Scripts\python.exe\" \"%~dp0backup.py\"" /sc daily /st 23:30 /ru SYSTEM /rl highest /f >nul

set PORT=8080
for /f %%p in ('".venv\Scripts\python.exe" -c "import core; core.load_config(); print(core.cfg('app','port','8080'))"') do set PORT=%%p
echo Opening Windows Firewall for port %PORT%...
netsh advfirewall firewall delete rule name="Vendor Gate" >nul 2>&1
netsh advfirewall firewall add rule name="Vendor Gate" dir=in action=allow protocol=TCP localport=%PORT% >nul

echo Starting Vendor Gate now...
schtasks /run /tn "VendorGate" >nul

echo.
echo Done. Vendor Gate now runs in the background and starts automatically with the server.
echo Open it from any PC:  http://^<server-IP^>:%PORT%   (https:// if https = true in config.ini)
echo Logs: %~dp0logs\app.log      Backups: see [backup] in config.ini
pause
