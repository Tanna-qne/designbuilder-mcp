@echo off
rem Offline install on Windows: no internet needed. Double-click, or run from cmd.
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
set "ROOT=%HERE%.."
set "B=%HERE%bundle"

if not exist "%B%\wheelhouse" (
  echo [x] %B%\wheelhouse not found. Run offline\make_bundle.sh on a machine with internet first.
  goto :end
)

py -3.12 --version >nul 2>&1
if errorlevel 1 (
  echo [!] Python 3.12 not found. Installing for this user from the bundle...
  for %%F in ("%B%\python-3.12*-amd64.exe") do "%%~fF" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1
  py -3.12 --version >nul 2>&1 || (echo [x] Python install failed. Run the python-3.12 exe in %B% by hand. & goto :end)
)

if not exist "%ROOT%\.venv\Scripts\python.exe" py -3.12 -m venv "%ROOT%\.venv" || goto :fail
"%ROOT%\.venv\Scripts\python.exe" -m pip install --no-index --find-links "%B%\wheelhouse" -r "%B%\requirements-offline.txt" || goto :fail

echo.
echo === Self test ===
pushd "%ROOT%" || goto :fail
"%ROOT%\.venv\Scripts\python.exe" -m pytest -q lighting_oa\test_lighting.py lighting_oa\demo\test_demo.py dxf_import\test_dxf.py offline_review\test_review.py
if errorlevel 1 (
  popd
  goto :fail
)
popd
echo.
echo [ok] Installed. Drag a .dxf onto offline\run_plan.bat to process a plan.
goto :end

:fail
echo [x] Install failed, see the messages above.
:end
pause
