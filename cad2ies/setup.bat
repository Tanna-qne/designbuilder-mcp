@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo ========================================
echo   cad2ies 一键环境安装
echo ========================================
echo.

if exist ".venv\Scripts\python.exe" (
    echo [已存在] 检测到 .venv，跳过新建，直接检查依赖...
    goto :check_deps
)

where uv >nul 2>&1
if %errorlevel%==0 (
    echo [1/2] 检测到 uv，正在创建 Python 3.12 虚拟环境...
    uv venv .venv --python 3.12
    if errorlevel 1 (
        echo [提示] 尝试用本机默认 Python 创建 .venv...
        uv venv .venv
    )
    if not exist ".venv\Scripts\python.exe" goto :fallback_py
    echo [2/2] 正在安装依赖...
    uv pip install --python ".venv\Scripts\python.exe" -r requirements.txt
    if errorlevel 1 (
        echo [提示] 默认源安装失败，尝试国内清华镜像...
        uv pip install --python ".venv\Scripts\python.exe" -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
    )
    goto :check_deps
)

:fallback_py
set "BASE_PY="
where py >nul 2>&1 && (
    py -3 --version >nul 2>&1 && set "BASE_PY=py -3"
)
if "%BASE_PY%"=="" (
    where python >nul 2>&1 && (
        python --version >nul 2>&1 && set "BASE_PY=python"
    )
)
if "%BASE_PY%"=="" (
    echo [错误] 这台电脑没有找到 Python 3（或 uv）。
    echo 请先安装 Python 3.12（安装时勾选 Add Python to PATH），再双击本脚本。
    echo 提示：如果你只需要跑纯 Python 离线脚本（room_params / check_tools / iesve_*.py），
    echo       可以直接用 IES VE 自带的 Python，无需安装本环境。
    pause
    exit /b 1
)

echo [1/2] 使用 %BASE_PY% 创建 .venv 虚拟环境...
%BASE_PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 虚拟环境创建失败。
    pause
    exit /b 1
)

echo [2/2] 正在安装依赖（可能需要 1-3 分钟）...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [提示] 默认源安装失败，尝试国内清华镜像...
    ".venv\Scripts\python.exe" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
)

:check_deps
echo.
echo 正在校验核心模块...
".venv\Scripts\python.exe" -c "import ezdxf, shapely, honeybee_ies, openpyxl; print('[OK] 核心模块全部就绪！')"
if errorlevel 1 (
    echo [失败] 依赖未安装完整。如公司网络限制 pip，请联系 IT 或先只使用纯标准库脚本。
    pause
    exit /b 1
)

echo.
echo ========================================
echo   安装完成！以后直接把 DXF / CSV 拖到 cad2ies.bat 即可。
echo ========================================
if "%~1"=="--no-pause" exit /b 0
pause
exit /b 0
