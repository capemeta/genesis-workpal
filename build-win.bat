@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   genesis WorkPal - Windows Installer Builder [DEV ONLY]
echo   [NOTICE] Local debug build only - no WorkPal update identity.
echo   [NOTICE] For Admin upload / release / auto-update, use:
echo            build-win-release.bat
echo ==================================================
echo.

set "PS_CMD=powershell"
where pwsh >nul 2>&1
if not errorlevel 1 (
    set "PS_CMD=pwsh"
)

echo Using shell: %PS_CMD%
echo Running: scripts\build-electron-exe.ps1 -NoSign %*
echo.

"%PS_CMD%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build-electron-exe.ps1" -NoSign %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo ==================================================
    echo   [ERROR] Build failed with exit code %EXIT_CODE%.
    echo ==================================================
    pause
    exit /b %EXIT_CODE%
)

echo ==================================================
echo   [OK] Build succeeded! Output is in dist\
echo ==================================================
pause
exit /b 0
