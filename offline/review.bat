@echo off
setlocal
set "ROOT=%~dp0.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (echo Run offline\install.bat first. & pause & exit /b 1)
"%PY%" "%ROOT%\offline_review\desktop.py" "%~f1"
if errorlevel 1 pause
