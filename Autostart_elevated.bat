@echo off
setlocal
rem Registers (or removes) a scheduled task that starts remouse-tray.exe at logon
rem with administrator rights and without a UAC prompt, so pen and touch input
rem also reach elevated windows (Task Manager, Device Manager, ...).
rem   Autostart_elevated.bat          install the task and start it now
rem   Autostart_elevated.bat remove   remove the task

set "TASK=reMarkable Mouse"
set "EXE=%~dp0remouse-tray.exe"
if not exist "%EXE%" set "EXE=%~dp0dist\remouse-tray.exe"
if not exist "%EXE%" (
    echo remouse-tray.exe was not found next to this script or in dist\.
    pause
    exit /b 1
)

net session >nul 2>&1
if errorlevel 1 (
    echo Requesting administrator rights...
    if "%~1"=="" (
        powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    ) else (
        powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0' -ArgumentList '%~1'"
    )
    exit /b
)

if /i "%~1"=="remove" (
    schtasks /Delete /TN "%TASK%" /F
    echo Removed.
) else (
    schtasks /Create /TN "%TASK%" /TR "\"%EXE%\"" /SC ONLOGON /RL HIGHEST /F
    if errorlevel 1 (
        echo Creating the task failed.
    ) else (
        echo.
        echo Installed: reMarkable Mouse starts with administrator rights at every logon.
        echo The tray menu item "Run as administrator" now uses this task without a prompt.
        echo Starting it now...
        schtasks /Run /TN "%TASK%" >nul
    )
)
pause
