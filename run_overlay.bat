@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================================
echo  Cyberpunk 2077 Breach Protocol Overlay - Launcher
echo ============================================================

REM 1. Locate a real Python 3 installation (ignore Windows Store stub)
set "PY_CMD="
call :find_python
if defined PY_CMD goto :check_deps

echo [Setup] Python 3 not found. Installing Python automatically...

where winget >nul 2>&1
if %errorlevel%==0 (
    echo [Setup] Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
) else (
    echo [Setup] winget not found. Downloading official Python 3.12 installer...
    set "PY_INSTALLER=%TEMP%\python-3.12.8-amd64.exe"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '!PY_INSTALLER!'"
    if exist "!PY_INSTALLER!" (
        echo [Setup] Running silent Python installation...
        "!PY_INSTALLER!" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
        del /f /q "!PY_INSTALLER!" >nul 2>&1
    )
)

REM Refresh PATH and re-check common Python install paths
call :find_python
if not defined PY_CMD (
    echo [ERROR] Python installation did not complete or PATH has not refreshed yet.
    echo Please close this window and run run_overlay.bat again, or install Python from https://www.python.org/downloads/
    pause
    exit /b 1
)

:check_deps
echo [Setup] Using Python: %PY_CMD%

REM 2. Check if all required libraries are installed
%PY_CMD% -c "import cv2, numpy, mss, PyQt6, win32gui, win32api" >nul 2>&1
if %errorlevel% neq 0 (
    echo [Setup] Missing dependencies detected. Installing from requirements.txt...
    %PY_CMD% -m ensurepip --upgrade >nul 2>&1
    %PY_CMD% -m pip install --upgrade pip
    %PY_CMD% -m pip install -r "%~dp0requirements.txt"
    if !errorlevel! neq 0 (
        echo [ERROR] Failed to install required libraries.
        pause
        exit /b 1
    )
    echo [Setup] Dependencies installed successfully!
)

REM 3. Launch overlay
echo [Launch] Starting overlay...
%PY_CMD% -u "%~dp0overlay.py" %*
if %errorlevel% neq 0 (
    echo [ERROR] Overlay exited with code %errorlevel%.
    pause
)
exit /b %errorlevel%

:find_python
REM Check python on PATH (must print Python 3.x and not be WindowsApps stub)
for /f "delims=" %%P in ('where python 2^>nul') do (
    echo "%%P" | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        "%%P" --version 2>nul | findstr /r "^Python 3\." >nul
        if not errorlevel 1 (
            set "PY_CMD="%%P""
            goto :eof
        )
    )
)
REM Check py launcher
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 --version 2>nul | findstr /r "^Python 3\." >nul
    if not errorlevel 1 (
        set "PY_CMD=py -3"
        goto :eof
    )
)
REM Check standard user/system install directories (in case PATH wasn't refreshed yet)
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "C:\Python3*" "C:\Program Files\Python3*") do (
    if exist "%%~D\python.exe" (
        set "PY_CMD="%%~D\python.exe""
        goto :eof
    )
)
goto :eof
