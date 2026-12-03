@echo off
setlocal
title BlueLink Server
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem BlueLink Server (Windows x64) - self-contained.
rem Bundles CPython 3.12 + WinRT + cryptography in runtime/.
rem No Python, Node.js or other runtime needs to be installed.
rem ---------------------------------------------------------------

set "PY=%~dp0runtime\python.exe"
set "CERT=%~dp0server\certs\cert.pem"
set "KEY=%~dp0server\certs\key.pem"

if not exist "%PY%" (
  echo [ERROR] runtime\python.exe not found.
  echo Please extract the COMPLETE zip, not only start.bat.
  pause
  exit /b 1
)

if not exist "%~dp0web\dist\index.html" (
  echo [ERROR] web\dist\index.html not found.
  echo Please extract the COMPLETE zip, not only start.bat.
  pause
  exit /b 1
)

if not exist "%CERT%" (
  echo [INFO] First run: generating self-signed HTTPS certificate...
  "%PY%" "%~dp0gen_certs.py" --out "%~dp0server\certs"
  if errorlevel 1 (
    echo [ERROR] Certificate generation failed.
    pause
    exit /b 1
  )
)

echo.
echo [INFO] Starting BlueLink Server...
echo [INFO] Console address is printed below (default https://localhost:9443/console).
echo [INFO] Phone: use the LAN address shown in the console.
echo [INFO] Data goes over Bluetooth only; Wi-Fi is only for loading the page.
echo.

"%PY%" "%~dp0server\server.py" --static "%~dp0web\dist" --cert "%CERT%" --key "%KEY%" --open %*

set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo [ERROR] Server exited with code %RC%.
pause
exit /b %RC%
