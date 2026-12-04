@echo off
REM DPS product photo URLs -> CSV (ASCII only, see tvrun.bat).
REM Double-click to query DPS, or drop a saved DPS response file onto this bat.
cd /d "%~dp0"
set "PYTHONUTF8=1"
chcp 65001 >nul
python --version >nul 2>&1 || (echo Python 3 is not installed. Install from python.org with "Add python.exe to PATH". & pause & exit /b 1)
python dps_photos.py %*
echo.
pause
