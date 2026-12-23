@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing cad2ies runtime. See README.md.
    pause
    exit /b 1
)
"%PY%" "%~dp0cad2ies.py" --desktop %*
if errorlevel 1 (
    echo CAD conversion incomplete.
    pause
    exit /b 1
)
