@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
set "PY=%SCRIPT_DIR%.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [错误] 找不到运行环境: %PY%
    echo 请先在 cad2ies 文件夹里执行:
    echo   uv venv .venv --python 3.12
    echo   uv pip install --python .venv\Scripts\python.exe -r requirements.txt
    pause
    exit /b 1
)

if "%~1"=="" (
    set /p "DXF_IN=请拖入或输入 DXF 文件路径: "
) else (
    set "DXF_IN=%*"
)

if "%DXF_IN%"=="" (
    echo 未输入文件，已退出。
    pause
    exit /b 1
)

set "HEIGHT=3.0"
set /p "HEIGHT=请输入层高/米（直接回车默认 3.0）: "
set "WWR=0.25"
set /p "WWR=请输入外墙窗墙比（直接回车默认 0.25）: "

echo.
echo 正在处理，请稍候...
"%PY%" "%SCRIPT_DIR%cad2ies.py" %DXF_IN% --height %HEIGHT% --wwr %WWR%
if errorlevel 1 (
    echo.
    echo [失败] 请查看上面的提示信息。
    pause
    exit /b 1
)

if not "%~1"=="" (
    set "OUT_DIR=%~dp1%~n1_ies"
    if exist "%OUT_DIR%" start "" "%OUT_DIR%"
)

echo.
pause
