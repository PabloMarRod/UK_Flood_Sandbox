@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\installed-v9.ok" goto run

rem UK Flood Sandbox. OpenSWMM 6.0.0a4 ships Windows installers for Python 3.10 to 3.13 only.
rem rasterio and pyogrio ship Windows packages for 64-bit x64 Python only. With a 32-bit or an
rem ARM64 Python, pip tries to build them from source and fails with "GDAL_VERSION is required".
set "CHECK=import sys, struct, platform; sys.exit(0 if struct.calcsize('P') == 8 and platform.machine().upper() == 'AMD64' else 1)"

set "PY="
for %%V in (3.13 3.12 3.11 3.10) do (
  if not defined PY (
    py -%%V-64 -c "%CHECK%" >nul 2>&1 && set "PY=py -%%V-64"
  )
  if not defined PY (
    py -%%V -c "%CHECK%" >nul 2>&1 && set "PY=py -%%V"
  )
)
if defined PY goto havepy

rem No 64-bit x64 Python found. Is there a supported version with the wrong architecture?
set "OTHER="
for %%V in (3.13 3.12 3.11 3.10) do (
  if not defined OTHER (
    py -%%V -c "import sys" >nul 2>&1 && set "OTHER=%%V"
  )
)
if defined OTHER goto wrongarch

echo.
echo No supported Python found. OpenSWMM needs Python 3.10 to 3.13, 64-bit.
echo Install Python 3.13 from https://www.python.org/downloads/windows/
echo It can sit alongside Python 3.14. Then run this file again.
echo.
pause
exit /b 1

:wrongarch
echo.
echo Found Python %OTHER%, but it is not a 64-bit x64 Python:
py -%OTHER% -c "import sys, struct, platform; print('  Python ' + sys.version.split()[0] + ', ' + str(struct.calcsize('P') * 8) + '-bit, ' + platform.machine())"
echo.
echo UK Flood Sandbox needs 64-bit x64 Python 3.10 to 3.13. Its mapping libraries
echo (rasterio and pyogrio) have no ready-made packages for 32-bit or ARM64 Python,
echo and installing them from source fails with "GDAL_VERSION is required".
echo.
echo Install Python 3.13 from https://www.python.org/downloads/windows/
echo and choose the "Windows installer (64-bit)". On a Windows on ARM computer
echo choose the 64-bit x64 installer too, not ARM64: it runs under emulation.
echo Then run this file again.
echo.
pause
exit /b 1

:havepy
rem Remove a .venv left over from a run with the wrong Python, so it is rebuilt.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "%CHECK%" >nul 2>&1 || (
    echo Removing an old .venv that was not made with 64-bit x64 Python ...
    rmdir /s /q ".venv"
  )
)
echo Setting up with %PY% ...
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto fail
".venv\Scripts\python.exe" -m pip install --only-binary=rasterio,pyogrio -r requirements.txt || goto fail
echo ok> ".venv\installed-v9.ok"

:run
".venv\Scripts\python.exe" server.py
pause
exit /b 0

:fail
echo.
echo Setup failed. See the messages above.
echo If they mention GDAL, rasterio or pyogrio, the Python used is probably not 64-bit x64.
echo Install 64-bit Python 3.13 from https://www.python.org/downloads/windows/
echo then delete the .venv folder and run this file again.
pause
exit /b 1
