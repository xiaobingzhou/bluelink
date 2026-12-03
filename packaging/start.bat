@echo off
setlocal
title BlueLink
cd /d "%~dp0"

if not exist "%~dp0dist\index.html" (
  echo.
  echo [ERROR] dist\index.html not found.
  echo Please extract the COMPLETE zip, not only start.bat.
  echo.
  pause
  exit /b 1
)

rem ---------------------------------------------------------------
rem Fallback chain:
rem   1) Python 3  -> HTTPS (full function, phone supported)
rem   2) Node.js   -> HTTPS (full function, phone supported)
rem   3) PowerShell-> HTTP  (localhost preview only, no Web Bluetooth)
rem ---------------------------------------------------------------

rem IMPORTANT: python/py/node may be .bat/.cmd shims (pyenv, conda).
rem Calling a batch file from a batch file WITHOUT "call" transfers control
rem and never returns, so "pause" below is skipped and the window closes.
call python -c "import sys" >nul 2>nul
if %errorlevel%==0 goto :run_python

call py -3 -c "import sys" >nul 2>nul
if %errorlevel%==0 goto :run_py_launcher

call node -v >nul 2>nul
if %errorlevel%==0 goto :run_node

goto :run_ps


:run_python
echo [INFO] Using Python 3 (HTTPS mode).
call python serve.py %*
goto :end

:run_py_launcher
echo [INFO] Using Python 3 via py launcher (HTTPS mode).
call py -3 serve.py %*
goto :end

:run_node
echo [INFO] Python not found, using Node.js (HTTPS mode).
call node serve.js %*
goto :end

:run_ps
echo.
echo [WARN] Neither Python nor Node.js found.
echo [WARN] This is the FRONTEND-ONLY preview package: it needs one of them
echo [WARN] to serve the page over HTTPS.
echo [WARN] For the full app (Bluetooth + local console, no install), download:
echo [WARN]   bluelink-center-^<version^>-windows-x64.zip
echo [WARN] Falling back to HTTP mode: localhost preview only, no Web Bluetooth.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0serve_http.ps1" %*

:end
echo.
pause
