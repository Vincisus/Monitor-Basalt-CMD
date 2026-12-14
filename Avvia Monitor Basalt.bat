@echo off
rem Monitor Basalt CMD - doppio clic per avviarlo (Windows 10 e 11).
rem Trova da solo Basalt su questo PC. Opzioni: --port 8090, --url http://ALTRO-PC:8080, --key CHIAVE
title Monitor Basalt CMD
cd /d "%~dp0"
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info[0] != 3)" >nul 2>nul && set "PY=python"
if not defined PY python3 -c "import sys" >nul 2>nul && set "PY=python3"
if not defined PY (
    echo.
    echo   Python 3 non e' installato su questo PC.
    echo.
    echo   Installalo in uno di questi due modi, poi rifai doppio clic qui:
    echo     1. scaricalo da https://www.python.org/downloads/  ^(spunta "Add python.exe to PATH"^)
    echo     2. oppure in PowerShell:  winget install Python.Python.3.13
    echo.
    pause
    exit /b 1
)
%PY% basalt-tui.py %*
if errorlevel 1 pause
