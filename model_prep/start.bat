@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if exist "%~dp0..\.venv\Scripts\python.exe" (
    "%~dp0..\.venv\Scripts\python.exe" "%~dp0prepare.py" %*
) else (
    where py >nul 2>nul
    if errorlevel 1 (
        python "%~dp0prepare.py" %*
    ) else (
        py -3 "%~dp0prepare.py" %*
    )
)
set "status=%ERRORLEVEL%"
pause
exit /b %status%
