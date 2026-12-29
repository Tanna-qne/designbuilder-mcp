@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo ========================================
echo   cad2ies One-Click Setup
echo ========================================
echo.

if exist ".venv\Scripts\python.exe" (
    echo [OK] Found existing .venv, checking packages...
    goto :check_deps
)

where uv >nul 2>&1
if %errorlevel%==0 (
    echo [1/2] Creating Python 3.12 venv with uv...
    uv venv .venv --python 3.12
    if errorlevel 1 uv venv .venv
    if not exist ".venv\Scripts\python.exe" goto :fallback_py
    echo [2/2] Installing dependencies...
    uv pip install --python ".venv\Scripts\python.exe" -r requirements.txt
    if errorlevel 1 (
        echo [Info] Retrying with Tsinghua PyPI mirror...
        uv pip install --python ".venv\Scripts\python.exe" -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    )
    goto :check_deps
)

:fallback_py
set "BASE_PY="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 --version >nul 2>&1
    if not errorlevel 1 set "BASE_PY=py -3"
)
if "%BASE_PY%"=="" (
    where python >nul 2>&1
    if %errorlevel%==0 (
        python --version >nul 2>&1
        if not errorlevel 1 set "BASE_PY=python"
    )
)
if "%BASE_PY%"=="" (
    echo [ERROR] Python 3 or uv was not found on this PC.
    echo Please install Python 3.12 ^(check "Add Python to PATH"^) and run setup.bat again.
    echo Note: pure-stdlib scripts ^(room_params, check_tools, iesve_*.py^) run directly in IES VE Python.
    pause
    exit /b 1
)

echo [1/2] Creating .venv with %BASE_PY%...
%BASE_PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Failed to create .venv.
    pause
    exit /b 1
)

echo [2/2] Installing dependencies ^(1-3 min^)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [Info] Retrying with Tsinghua PyPI mirror...
    ".venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
)

:check_deps
echo.
echo Checking core modules...
".venv\Scripts\python.exe" -c "import ezdxf, shapely, honeybee_ies, openpyxl; print('[OK] All core modules ready!')"
if errorlevel 1 (
    echo [FAILED] Packages incomplete. If corporate network blocks pip, contact IT or use pure-stdlib scripts.
    pause
    exit /b 1
)

echo.
echo ========================================
echo   Setup complete! Drag DXF/CSV onto cad2ies.bat to use.
echo ========================================
if "%~1"=="--no-pause" exit /b 0
pause
exit /b 0