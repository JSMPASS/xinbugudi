@echo off
rem 星布谷地 · 自动化悬浮窗
rem 首选双击桌面「星布谷地自动化」快捷方式（已带管理员标志）。
rem 本文件也可右键"以管理员身份运行"。
setlocal
cd /d "%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [!] 需要管理员权限：右键本文件 - 以管理员身份运行
    echo     或直接用桌面「星布谷地自动化」快捷方式。
    timeout /t 5 >nul
    exit /b 1
)

tasklist /FI "IMAGENAME eq PetitPlanet.exe" 2>nul | find /I "PetitPlanet.exe" >nul
if %errorlevel% neq 0 (
    echo [!] 没检测到游戏 PetitPlanet.exe 在运行，请先打开游戏。
    timeout /t 4 >nul
    exit /b 1
)

start "" "F:\ComfyUI\python_embeded\pythonw.exe" "%~dp0fishing_hud.py"
exit /b 0
