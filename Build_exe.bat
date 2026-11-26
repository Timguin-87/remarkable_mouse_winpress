@echo off
setlocal
cd /d "%~dp0"

rem Build dist\remouse-tray.exe in a private virtual environment so the build
rem never depends on which Python / packages happen to be on the PATH.
set "VENV=.venv-build"
set "PY=%VENV%\Scripts\python.exe"

if not exist "%PY%" (
    echo Creating build environment in %VENV% ...
    python -m venv "%VENV%" || goto :fail
)

echo Installing build dependencies ...
"%PY%" -m pip install --quiet --disable-pip-version-check -r requirements-build.txt || goto :fail

echo Generating icon ...
"%PY%" make_ico.py || goto :fail

echo Building exe ...
"%PY%" -m PyInstaller --noconfirm --clean remouse-tray.spec || goto :fail

echo.
echo Done: dist\remouse-tray.exe
goto :end

:fail
echo.
echo BUILD FAILED - see messages above.

:end
pause
