@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   genesis WorkPal - Backend Launcher
echo ==================================================
echo.

echo [1/2] Stopping any existing backend/service instances...
uv run jiuwenswarm-stop >nul 2>&1
uv run jiuwenswarm-start --stop default >nul 2>&1

echo [2/2] Starting backend service (app mode)...
echo Close this window or press Ctrl+C to stop backend.
echo.
set "WORKBENCH_LOCAL_RUNTIME=1"
if not defined GENESIS_DEPLOYMENT_MODE set "GENESIS_DEPLOYMENT_MODE=private"
if not defined GENESIS_AUTH_CONFIG_LOCKED set "GENESIS_AUTH_CONFIG_LOCKED=0"
uv run jiuwenswarm-start app

echo.
echo Backend exited.
pause
