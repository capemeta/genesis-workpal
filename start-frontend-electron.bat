@echo off
setlocal EnableExtensions
set "ROOT_DIR=%~dp0"
set "FRONTEND_DIR=%ROOT_DIR%jiuwenswarm\channels\web\frontend"
set "ELECTRON_DIR=%ROOT_DIR%jiuwenswarm\channels\desktop\electron"
set "DEV_URL=http://127.0.0.1:5173"
set "STARTED_VITE=0"

echo ==================================================
echo   genesis WorkPal - Frontend + Electron Launcher
echo ==================================================
echo Note: Start backend first via start-backend.bat (127.0.0.1:19000).
echo.

echo [1/4] Checking frontend dependencies...
if not exist "%FRONTEND_DIR%\node_modules\.bin\vite.cmd" (
    echo Frontend dependencies missing. Running npm ci...
    pushd "%FRONTEND_DIR%"
    call npm ci
    if errorlevel 1 (
        popd
        echo [ERROR] Frontend npm ci failed!
        pause
        exit /b 1
    )
    popd
) else (
    echo Frontend dependencies OK.
)

echo [2/4] Checking Electron dependencies...
if not exist "%ELECTRON_DIR%\node_modules\electron" (
    echo Electron dependencies missing. Running npm ci...
    pushd "%ELECTRON_DIR%"
    call npm ci
    if errorlevel 1 (
        popd
        echo [ERROR] Electron npm ci failed!
        pause
        exit /b 1
    )
    popd
) else (
    echo Electron dependencies OK.
)

echo [3/4] Ensuring Vite dev server is running (%DEV_URL%)...
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%DEV_URL%' -TimeoutSec 2; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo Starting Vite dev server in background window...
    start "WorkPal-Vite-Dev" /min cmd /c "cd /d ""%FRONTEND_DIR%"" && npm run dev"
    set "STARTED_VITE=1"
    echo Waiting for Vite dev server to be ready...
    powershell -NoProfile -Command "$ok=$false; for($i=0; $i -lt 45; $i++){ try { Invoke-WebRequest -UseBasicParsing -Uri '%DEV_URL%' -TimeoutSec 2 | Out-Null; $ok=$true; break } catch { Start-Sleep -Seconds 1 } }; if($ok){ exit 0 } else { exit 1 }"
    if errorlevel 1 (
        echo [ERROR] Timed out waiting for Vite dev server at %DEV_URL%.
        taskkill /FI "WINDOWTITLE eq WorkPal-Vite-Dev*" /T /F >nul 2>&1
        pause
        exit /b 1
    )
    echo Vite dev server is ready.
) else (
    echo Reusing existing Vite dev server at %DEV_URL%.
)

echo [4/4] Launching Electron desktop client (HMR + Native Workbench)...
echo Close Electron window or press Ctrl+C to stop.
echo.
set "JIUWENSWARM_ELECTRON_FRONTEND_ONLY=1"
set "JIUWENSWARM_ELECTRON_DEV_URL=%DEV_URL%"
if not defined GENESIS_DEPLOYMENT_MODE set "GENESIS_DEPLOYMENT_MODE=private"
if not defined GENESIS_AUTH_CONFIG_LOCKED set "GENESIS_AUTH_CONFIG_LOCKED=0"
pushd "%ELECTRON_DIR%"
node launch.cjs --vite-dev
set "ELECTRON_EXIT=%ERRORLEVEL%"
popd

if "%STARTED_VITE%"=="1" (
    echo Stopping background Vite dev server...
    taskkill /FI "WINDOWTITLE eq WorkPal-Vite-Dev*" /T /F >nul 2>&1
)

echo.
echo Electron exited with code %ELECTRON_EXIT%.
pause
exit /b %ELECTRON_EXIT%
