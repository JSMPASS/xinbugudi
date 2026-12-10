@echo off
rem ===========================================================
rem  Petit Planet Helper - top level launcher
rem  Mirrors the same launcher that lives in 03_portable\
rem  ASCII only: non-ASCII paths break on other locales.
rem ===========================================================
setlocal
cd /d "%~dp0"

if not exist "%~dp003_portable\start.bat" (
    echo [ERROR] 03_portable\start.bat not found.
    echo         Extract the whole zip; do not run from inside the archive.
    pause
    exit /b 1
)

call "%~dp003_portable\start.bat"
exit /b %errorlevel%
