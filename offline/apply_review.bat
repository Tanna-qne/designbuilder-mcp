@echo off
rem After picking types in lighting_oa.xlsx (Review Required): save them to history.csv and recalculate.
rem   apply_review.bat "output folder from run_plan.bat"   (or drag the folder onto this file)
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
set "ROOT=%HERE%.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
set "OUT=%~f1"
if not exist "%OUT%\lighting_oa.xlsx" (echo [x] No lighting_oa.xlsx in "%OUT%". & goto :end)
set "EXHAUST_RATE="
set "LPD=%ROOT%\lighting_oa\tables\lpd_90_1.csv"
set "OA=%ROOT%\lighting_oa\tables\oa_62_1.csv"
if exist "%HERE%settings.bat" call "%HERE%settings.bat"
set "LO=--lpd "%LPD%" --oa "%OA%" --fixtures "%OUT%\fixtures_by_room.csv" --history "%HERE%history.csv""
if defined EXHAUST_RATE set "LO=%LO% --exhaust_rate %EXHAUST_RATE%"
pushd "%ROOT%\lighting_oa"
"%PY%" lighting_oa.py "%OUT%\rooms.json" %LO% --apply_review "%OUT%\lighting_oa.xlsx" --out "%OUT%\lighting_oa.xlsx"
popd
echo [ok] Updated %OUT%\lighting_oa.xlsx
:end
pause
