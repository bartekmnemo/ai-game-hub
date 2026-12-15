@echo off
cd /d "%~dp0"
if exist "dist\ai-game-hub\ai-game-hub.exe" (
    start "" "%~dp0dist\ai-game-hub\ai-game-hub.exe"
    exit /b 0
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" -m hub --gui
    exit /b 0
)
call start_hub.bat --gui
