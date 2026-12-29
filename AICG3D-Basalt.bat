@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

set "PY="
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto run

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto run

:no_python
echo [AICG3D-Basalt] Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/ and enable "Add python.exe to PATH".
echo.
pause
exit /b 1

:run
%PY% "%~dp0launcher.py" %*
if errorlevel 1 goto failed
endlocal
exit /b 0

:failed
echo.
echo [AICG3D-Basalt] Launcher exited with an error. See data\logs\launcher.log for details.
pause
endlocal
exit /b 1
