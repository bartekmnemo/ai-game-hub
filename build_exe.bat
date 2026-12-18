@echo off
:: Buduje dist\ai-game-hub\ai-game-hub.exe (PyInstaller, tryb onedir).
:: Wagi modeli NIE trafiaja do exe - Hub czyta je z ich jedynego miejsca na dysku.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Najpierw uruchom start_hub.bat, zeby utworzyc .venv
    exit /b 1
)
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean ai-game-hub.spec || exit /b 1
copy /Y config.yaml "dist\ai-game-hub\config.yaml" >nul
copy /Y API_CONTRACT.md "dist\ai-game-hub\API_CONTRACT.md" >nul
copy /Y GAME_DEV_GUIDE.md "dist\ai-game-hub\GAME_DEV_GUIDE.md" >nul
copy /Y README.md "dist\ai-game-hub\README.md" >nul
copy /Y LICENSE "dist\ai-game-hub\LICENSE.txt" >nul
copy /Y THIRD_PARTY.md "dist\ai-game-hub\THIRD_PARTY.md" >nul
copy /Y config.local.example.yaml "dist\ai-game-hub\config.local.example.yaml" >nul
if exist config.local.yaml copy /Y config.local.yaml "dist\ai-game-hub\config.local.yaml" >nul
:: Wersja przenosna: dane, logi i ustawienia obok exe (instalator pomija ten plik i trzyma je w %%LOCALAPPDATA%%)
echo Wersja przenosna - dane obok exe. Usun ten plik, aby trzymac je w %%LOCALAPPDATA%%\AI Game Hub.> "dist\ai-game-hub\portable.txt"
echo.
echo Gotowe: dist\ai-game-hub\ai-game-hub.exe
