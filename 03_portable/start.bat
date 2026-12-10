@echo off
rem ===========================================================
rem  Petit Planet Helper - portable launcher
rem  The game runs elevated; this tool must run elevated too,
rem  otherwise Windows UIPI silently drops all synthetic input.
rem  ASCII only on purpose: a .bat with non-ASCII paths breaks
rem  on machines with a different system locale / code page.
rem ===========================================================
setlocal
cd /d "%~dp0"

set "PYW=%~dp0python\pythonw.exe"
set "PYC=%~dp0python\python.exe"
set "APP=%~dp0program\fishing_hud.py"

if not exist "%PYW%" goto no_python
if not exist "%APP%" goto no_app

rem --- already admin? if not, relaunch self elevated ---
net session >nul 2>&1
if errorlevel 1 goto elevate

start "" "%PYW%" "%APP%"
exit /b 0

:elevate
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs" >nul 2>&1
if errorlevel 1 goto elev_fail
exit /b 0

:no_python
echo [ERROR] python runtime not found:
echo         %PYW%
echo         Extract the whole zip; do not run from inside the archive.
pause
exit /b 1

:no_app
echo [ERROR] program not found:
echo         %APP%
echo         Extract the whole zip; do not run from inside the archive.
pause
exit /b 1

:elev_fail
echo [ERROR] Could not request administrator rights.
echo         Right-click start.bat and choose "Run as administrator".
pause
exit /b 1
