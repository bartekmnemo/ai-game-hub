@echo off
:: ai-game-hub - start w trybie deweloperskim (venv). Dodatkowe flagi: --tunnel, --headless, --port 8001
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ai-game-hub] Tworze srodowisko .venv ...
    py -3.13 -m venv .venv || python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
title ai-game-hub
".venv\Scripts\python.exe" -m hub --auto-ollama %*
