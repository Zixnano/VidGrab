@echo off
setlocal
cd /d "%~dp0..\"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 tools\make_overview.py %*
) else (
  python tools\make_overview.py %*
)
echo.
if "%~1"=="" pause
endlocal
