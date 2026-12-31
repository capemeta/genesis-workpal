@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   genesis WorkPal - Windows Release Builder
echo   Usage: build-win-release.bat [--profile local^|test^|prod] [--reuse-backend]
echo          build-win-release.bat --list-profiles
echo ==================================================
echo.

set "PYTHON_CMD=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_CMD%" (
    where python >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_CMD=python"
    ) else (
        echo [ERROR] Python executable not found ^(.venv\Scripts\python.exe or python^).
        echo Please run "uv sync" first.
        pause
        exit /b 1
    )
)

set "PASSTHROUGH=0"
if "%~1"=="--init-key" set "PASSTHROUGH=1"
if "%~1"=="--list-profiles" set "PASSTHROUGH=1"

if "%PASSTHROUGH%"=="1" (
    "%PYTHON_CMD%" -B "%~dp0scripts\run_workpal_release.py" %*
) else (
    "%PYTHON_CMD%" -B "%~dp0scripts\run_workpal_release.py" --platform windows %*
)
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo ==================================================
    echo   [ERROR] Release build failed with exit code %EXIT_CODE%.
    echo ==================================================
    pause
    exit /b %EXIT_CODE%
)

echo ==================================================
echo   [OK] Windows release bundle succeeded!
echo   Output: dist\workpal-release\
echo ==================================================
pause
exit /b 0
