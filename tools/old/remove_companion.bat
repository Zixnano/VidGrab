@echo off
rem Run once from the repo root (the folder with .git). Deletes the old companion files.
cd /d "%~dp0"
if not exist backend\api.py (echo Put this in the repo root first. & pause & exit /b 1)
if exist backend\companion rmdir /s /q backend\companion
if exist backend\tools\make_egg_sheet.py del /q backend\tools\make_egg_sheet.py
if exist extension\bg-companion.js del /q extension\bg-companion.js
if exist extension\companion-anim.js del /q extension\companion-anim.js
if exist extension\companion-panel.js del /q extension\companion-panel.js
if exist backend\tests\test_core.py del /q backend\tests\test_core.py
if exist backend\tests\test_games.py del /q backend\tests\test_games.py
if exist backend\tests\test_qt_smoke.py del /q backend\tests\test_qt_smoke.py
if exist backend\tests\test_services.py del /q backend\tests\test_services.py
if exist backend\tests\test_v5_hardening.py del /q backend\tests\test_v5_hardening.py
if exist backend\tests\test_js_parity.py del /q backend\tests\test_js_parity.py
if exist backend\tests\js_anim_dump.js del /q backend\tests\js_anim_dump.js
if exist backend\tests\js_panel_smoke.js del /q backend\tests\js_panel_smoke.js
if exist backend\tests\qt_stub.py del /q backend\tests\qt_stub.py
echo Done.
pause
