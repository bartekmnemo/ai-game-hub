@echo off
chcp 65001 >nul
title AI Game Hub - Domowe Wi-Fi (HTTPS)
cd /d "%~dp0"
if not exist logs mkdir logs

set OLLAMA_FLASH_ATTENTION=1
set OLLAMA_KV_CACHE_TYPE=q8_0
set STARTED_OLLAMA=0

powershell -NoProfile -Command "try { (New-Object Net.Sockets.TcpClient('127.0.0.1', 11434)).Close(); exit 0 } catch { exit 1 }"
if errorlevel 1 (
    echo Uruchamiam Ollame...
    where ollama >nul 2>&1
    if errorlevel 1 (
        start /b "" "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve >logs\ollama.log 2>&1
    ) else (
        start /b "" ollama serve >logs\ollama.log 2>&1
    )
    set STARTED_OLLAMA=1
    timeout /t 3 /nobreak >nul
)

".venv\Scripts\python.exe" -c "from hub.tls import detect_lan_ipv4; from hub.config import load_settings; s=load_settings(); ip=detect_lan_ipv4(); k=s.security.api_key or ''; q=('?api_key='+k) if k else ''; print('\n============================================================'); print('  AI-GAME-HUB - TRYB DOMOWE WI-FI (AUTO-HTTPS)'); print('============================================================'); print(f'  Na tym PC:      https://127.0.0.1:{s.server.port}/playground'); print(f'  Na telefonie:   https://{ip}:{s.server.port}/playground{q}'); print(f'  Certyfikat:     https://{ip}:{s.server.port}/tls/cert.pem'); print('  Aby WYLACZYC:   zamknij to okno (X) albo nacisnij Ctrl+C.'); print('============================================================\n')"

".venv\Scripts\python.exe" -m hub --lan

if "%STARTED_OLLAMA%"=="1" (
    taskkill /f /im ollama.exe >nul 2>&1
)
echo Hub zatrzymany.
