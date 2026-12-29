@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo First run detected - running setup.bat...
    call "%~dp0setup.bat" --no-pause
    if errorlevel 1 exit /b 1
)
"%PY%" "%~dp0cad2ies.py" --desktop %*
if errorlevel 1 (
    echo CAD conversion incomplete.
    pause
    exit /b 1
)