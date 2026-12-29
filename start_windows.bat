@echo off
setlocal
cd /d "%~dp0"
rem UK Flood Sandbox, with its log shown in this window. To start it without a window, double-click
rem "UK Flood Sandbox.pyw" (or the desktop shortcut the loading page offers to add).
rem The launcher finds a 64-bit x64 Python 3.10 to 3.13 for the app and sets it up on the first start.
set "PY="
py -3 -c "import sys" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1 && set "PY=python"
if defined PY goto run
echo.
echo No Python found. UK Flood Sandbox needs a 64-bit x64 Python 3.10 to 3.13.
echo Install Python 3.13 from https://www.python.org/downloads/windows/ (the "Windows installer (64-bit)"),
echo then run this file again. It can sit alongside other Python versions.
echo.
pause
exit /b 1

:run
%PY% launcher.py --console
pause
