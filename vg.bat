@echo off
cd /d "%~dp0"
:menu
cls
echo Video Grabber
echo.
echo   1. Push to GitHub
echo   2. Update the code bundle
echo   3. Make project overview
echo   4. Screenshot the app and extension
echo   0. Close
echo.
set "n="
set /p n=Pick a number: 
if "%n%"=="0" exit /b
if "%n%"=="1" cmd /c "tools\push.bat"
if "%n%"=="2" cmd /c "tools\update_bundle.bat"
if "%n%"=="3" cmd /c "tools\make_overview.bat"
if "%n%"=="4" cmd /c "tools\snapshot.bat"
cd /d "%~dp0"
goto menu
