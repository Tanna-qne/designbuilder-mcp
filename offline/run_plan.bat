@echo off
rem One plan, all steps: rooms -> fixtures -> gbXML -> lighting / outdoor air Excel.
rem   Drag a .dxf onto this file, or: run_plan.bat plan.dxf [extra dxf_rooms.py options]
rem   Chinese millimetre drawings: run_plan.bat plan.dxf --scale 0.001 --close 500 --wall_max 300 --line_buf 25
rem Optional files next to this script (create them once, reused every run):
rem   Each output folder has a separate history.csv.
rem   settings.bat  e.g.  set HEIGHT=3.0  /  set EXHAUST_RATE=50  /  set LPD=..\lighting_oa\tables\lpd_2019.csv
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
set "ROOT=%HERE%.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (echo [x] Run offline\install.bat first. & goto :end)
if "%~1"=="" (echo [x] Drag a .dxf file onto this script. & goto :end)

set "HEIGHT=3.0"
set "EXHAUST_RATE="
set "LPD=%ROOT%\lighting_oa\tables\lpd_90_1.csv"
set "OA=%ROOT%\lighting_oa\tables\oa_62_1.csv"
if exist "%HERE%settings.bat" call "%HERE%settings.bat"

set "DXF=%~f1"
shift
set "EXTRA="
:args
if "%~1"=="" goto :go
set "EXTRA=%EXTRA% %1"
shift
goto :args

:go
for /f %%T in ('"%PY%" -c "import datetime;print(datetime.datetime.now().strftime('%%Y%%m%%d_%%H%%M%%S_%%f'))"') do set "STAMP=%%T"
for %%D in ("%DXF%") do set "OUT=%%~dpnD_%STAMP%"
mkdir "%OUT%" || goto :fail
echo Output: %OUT%

echo.
echo === 1/4 rooms ===
"%PY%" "%ROOT%\dxf_import\dxf_rooms.py" "%DXF%" --out "%OUT%" %EXTRA% || goto :fail
echo.
echo === 2/4 fixtures ===
"%PY%" "%ROOT%\dxf_import\dxf_fixtures.py" "%DXF%" --rooms "%OUT%\rooms.json" --out "%OUT%" || goto :fail
echo.
echo === 3/4 gbXML ===
"%PY%" "%ROOT%\dxf_import\rooms_to_gbxml.py" "%OUT%\rooms.json" --height %HEIGHT% --out "%OUT%" || echo [!] gbXML step failed, continuing with the lighting sheet.
if exist "%OUT%\dxf_model.xml" "%PY%" "%ROOT%\dxf_import\check_gbxml.py" "%OUT%\dxf_model.xml"
echo.
echo === 4/4 lighting and outdoor air ===
set "LO=--lpd "%LPD%" --oa "%OA%" --fixtures "%OUT%\fixtures_by_room.csv" --history "%OUT%\history.csv""
if defined EXHAUST_RATE set "LO=%LO% --exhaust_rate %EXHAUST_RATE%"
pushd "%ROOT%\lighting_oa" || goto :fail
"%PY%" lighting_oa.py "%OUT%\rooms.json" %LO% --out "%OUT%\lighting_oa.xlsx"
if errorlevel 1 (
  popd
  goto :fail
)
popd
echo.
echo [ok] Done. Open lighting_oa.xlsx, check Review Required, pick types in the dropdowns, save, then run:
echo    offline\apply_review.bat "%OUT%"
start "" "%OUT%"
goto :end

:fail
echo [x] Step failed, see the messages above. Check layer names (--wall, --label) and --scale.
:end
pause
