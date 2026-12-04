@echo off
REM ===========================================================
REM  dps_photos.bat: log in to the company SSO (same way as dswcal)
REM  and save DPS product photo URLs as dps_photos.csv here.
REM  Save the SSO id + password once on the screen; they are kept
REM  encrypted with Windows DPAPI (account.json, this PC only).
REM    dps_photos.bat            open the screen (browser, 127.0.0.1)
REM    dps_photos.bat fetch      fetch in this console window
REM    dps_photos.bat /q         no prompts, no pause (Task Scheduler)
REM    dps_photos.bat account    save the id + password again
REM  Drop a saved DPS response / product_images.json on it -> CSV.
REM  ASCII ONLY - Korean text lives in Python (dpsphoto/).
REM ===========================================================
title dpsphoto
set "DPS_Q="
if /I "%~1"=="/q" set "DPS_Q=1"
set "DPS_HERE=%~dp0"
cd /d "%~dp0"
if not exist "out" mkdir out

python --version >nul 2>&1
if errorlevel 1 goto NOPYTHON

if exist "venv\Scripts\activate.bat" goto ACTIVATE
echo Creating virtual environment (first run only)...
python -m venv venv
if errorlevel 1 goto VENVFAIL

:ACTIVATE
call venv\Scripts\activate.bat
python -c "import win32crypt" >nul 2>&1
if not errorlevel 1 goto RUN
echo Installing libraries (pywin32)...
python -m pip install pywin32 >nul 2>&1

:RUN
python -m dpsphoto %*
set "DPS_RC=%errorlevel%"
goto END

:NOPYTHON
echo [ERROR] Python not found on PATH.
echo         Install from https://www.python.org (check "Add python.exe to PATH").
set "DPS_RC=1"
goto END

:VENVFAIL
echo [ERROR] Could not create the virtual environment.
set "DPS_RC=1"

:END
if not defined DPS_Q (echo. & pause)
exit /b %DPS_RC%
