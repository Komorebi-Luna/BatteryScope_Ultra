@echo off
setlocal
cd /d "%~dp0.."
python scripts\build.py %*
if errorlevel 1 (
    echo [ERROR] Build failed with exit code %errorlevel%.
    exit /b %errorlevel%
)
echo [DONE] Output is ready in dist\
