@echo off
setlocal
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem Fallback chain:
rem   1) Python 3  -> HTTPS (full function, phone supported)
rem   2) Node.js   -> HTTPS (full function, phone supported)
rem   3) PowerShell-> HTTP  (localhost preview only, no Web Bluetooth)
rem ---------------------------------------------------------------

python -c "import sys" >nul 2>nul
if %errorlevel%==0 goto :run_python

py -3 -c "import sys" >nul 2>nul
if %errorlevel%==0 goto :run_py_launcher

node -v >nul 2>nul
if %errorlevel%==0 goto :run_node

goto :run_ps


:run_python
echo [INFO] Using Python 3 (HTTPS mode).
python serve.py %*
goto :end

:run_py_launcher
echo [INFO] Using Python 3 via py launcher (HTTPS mode).
py -3 serve.py %*
goto :end

:run_node
echo [INFO] Python not found, using Node.js (HTTPS mode).
node serve.js %*
goto :end

:run_ps
echo.
echo [WARN] Neither Python nor Node.js found.
echo [WARN] Falling back to HTTP mode: localhost preview only.
echo [WARN] Web Bluetooth on phones needs HTTPS and will NOT work here.
echo [WARN] Install Python 3 (recommended) or Node.js for full function.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0serve_http.ps1" %*

:end
echo.
pause
