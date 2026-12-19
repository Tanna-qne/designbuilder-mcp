@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if exist "%~dp0..\.venv\Scripts\python.exe" (
    "%~dp0..\.venv\Scripts\python.exe" "%~dp0review_results.py" %*
) else (
    where py >nul 2>nul
    if errorlevel 1 (
        python "%~dp0review_results.py" %*
    ) else (
        py -3 "%~dp0review_results.py" %*
    )
)
set "status=%ERRORLEVEL%"
pause
exit /b %status%
