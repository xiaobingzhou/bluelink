@echo off
setlocal
title BlueLink Client
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem BlueLink Client (Windows x64) - self-contained GUI.
rem Bundles CPython 3.12 + WinRT + Tcl/Tk in runtime/.
rem No Python / admin / HTTPS certificate required.
rem ---------------------------------------------------------------

set "PY=%~dp0runtime\python.exe"
set "TCL=%~dp0runtime\tcl\tcl8.6"
set "TK=%~dp0runtime\tcl\tk8.6"

if not exist "%PY%" (
  echo [ERROR] runtime\python.exe not found. Extract the COMPLETE zip.
  pause
  exit /b 1
)

set "TCL_LIBRARY=%TCL%"
set "TK_LIBRARY=%TK%"

"%PY%" "%~dp0client\client.py" %*

set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo [ERROR] Client exited with code %RC%.
pause
exit /b %RC%
