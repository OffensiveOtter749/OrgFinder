@echo off
rem OrgScrapper - Windows launcher for the source version.
rem Double-click this file. The first start creates a private Python environment (.venv)
rem and installs the dependencies; later starts open the app straight away.
setlocal
cd /d "%~dp0"
title OrgScrapper

set "PY="
where py >nul 2>nul && py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo.
  echo  Python 3.10 or newer was not found on this computer.
  echo.
  echo  Either install Python from https://www.python.org/downloads/
  echo  ^(tick "Add python.exe to PATH" during setup^), then double-click this file again,
  echo  or download the ready-made OrgScrapper-windows.zip, which needs no Python at all.
  echo.
  start "" "https://www.python.org/downloads/"
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo First start: creating a private Python environment in .venv ...
  %PY% -m venv .venv || goto :fail
)

rem Install dependencies on the first start, and again only when requirements.txt changes.
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if errorlevel 1 (
  echo Installing dependencies. This takes a minute or two the first time ...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r requirements.txt || goto :fail
  copy /y requirements.txt ".venv\requirements.installed" >nul
)

".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
exit /b %errorlevel%

:fail
echo.
echo  Setup failed. Check your internet connection, then double-click this file again.
echo  If it keeps failing, delete the .venv folder and retry.
pause
exit /b 1
