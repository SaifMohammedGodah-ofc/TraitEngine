@echo off
title TraitEngine launcher
cd /d "%~dp0"
where python >nul 2>nul || (echo Python was not found on PATH. & pause & exit /b 1)
python -c "import PySide6, PIL" 2>nul || python -m pip install Pillow PySide6
python nft_gui_updated_math.py
if errorlevel 1 pause
