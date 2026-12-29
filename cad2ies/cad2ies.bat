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
    echo.
    echo CAD conversion incomplete.
    if exist "%~dp0error_reports\LATEST_ERROR.txt" (
        echo Safe desensitized report saved to: "%~dp0error_reports\LATEST_ERROR.txt"
    )
    pause
    exit /b 1
)