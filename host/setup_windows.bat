@echo off
setlocal
cd /d "%~dp0"

set "PY="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    python --version >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo ERROR: Python was not found.
    echo Install Python 3.10+ from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" in the installer.
    pause
    exit /b 1
)

echo Using %PY%
%PY% -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail

> run.bat echo @echo off
>> run.bat echo cd /d "%%~dp0"
>> run.bat echo if exist ".venv\Scripts\pythonw.exe" (start "" ".venv\Scripts\pythonw.exe" app.py %%*) else (".venv\Scripts\python.exe" app.py %%*)

echo.
echo Done. Double-click run.bat to start the app (close the Arduino Serial Monitor first).
pause
exit /b 0

:fail
echo.
echo ERROR: setting up the virtual environment or installing packages failed. See messages above.
pause
exit /b 1
