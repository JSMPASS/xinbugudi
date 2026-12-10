@echo off
rem ===========================================================
rem  Petit Planet Helper - update from GitHub
rem  Downloads only the source files (a few hundred KB),
rem  not the whole 125 MB repository.
rem ===========================================================
setlocal
cd /d "%~dp0"

set "PY=%~dp003_portable\python\python.exe"
if not exist "%PY%" set "PY=python"

echo.
echo   Checking GitHub for a newer version...
echo.
"%PY%" "%~dp0update.py" %*
echo.
pause
