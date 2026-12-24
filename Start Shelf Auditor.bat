@echo off
cd /d "%~dp0"
title Shelf Auditor
set PY=python
where py >nul 2>nul && set PY=py
%PY% -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo.
  echo Could not install what Shelf Auditor needs. Is Python installed?
  echo Get it from python.org and tick "Add Python to PATH".
  pause
  exit /b 1
)
echo Leave this window open while you use Shelf Auditor. Close it to stop.
%PY% shelf_auditor.py --open
pause
