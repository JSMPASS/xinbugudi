@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem ============================================================
rem  星布谷地助手 · 便携版启动器
rem  游戏是管理员进程，本工具必须同样以管理员运行，否则键鼠会被丢弃。
rem  用 PowerShell 自提权，UAC 点"是"即可。
rem ============================================================
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

set "PYW=%~dp0python\pythonw.exe"
set "APP=%~dp0程序\fishing_hud.py"

if not exist "%PYW%" (
    echo 找不到便携 Python：%PYW%
    pause
    exit /b 1
)
if not exist "%APP%" (
    echo 找不到程序：%APP%
    pause
    exit /b 1
)

start "" "%PYW%" "%APP%"
exit /b 0
