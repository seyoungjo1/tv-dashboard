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
REM  Starts with: venv -> pywin32 -> update (token.txt, like dswcal).
REM  ASCII ONLY - Korean text lives in Python (dpsphoto/).
REM ===========================================================
REM  self-heal: if launched as dps_photos_vX.bat, overwrite dps_photos.bat with myself
echo "%~nx0"| findstr /I /C:"dps_photos_v" >nul && copy /y "%~f0" "%~dp0dps_photos.bat" >nul 2>&1
title dpsphoto
set "DPSPHOTO_RUNNING_BAT=%~f0"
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
if /I not "%~1"=="update" python -m dpsphoto update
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
