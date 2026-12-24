@echo off
cd /d "%~dp0..\"
python -c "import playwright" 2>nul || python -m pip install playwright
python tools\snapshot.py
pause
