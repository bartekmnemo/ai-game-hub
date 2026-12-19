@echo off
:: Buduje instalator dist_installer\AI-Game-Hub-Setup-<wersja>.exe z dist\ai-game-hub (najpierw build_exe.bat).
:: Wymaga darmowego Inno Setup 6: winget install JRSoftware.InnoSetup
cd /d "%~dp0"
if not exist "dist\ai-game-hub\ai-game-hub.exe" (
    echo Najpierw uruchom build_exe.bat
    exit /b 1
)
set "ISCC="
for %%P in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe") do (
    if exist %%P set "ISCC=%%~P"
)
if not defined ISCC (
    echo Nie znaleziono Inno Setup 6. Zainstaluj: winget install JRSoftware.InnoSetup
    exit /b 1
)
set "VER="
:: wersja z hub\version.py (linia: __version__ = "X.Y.Z")
for /f "tokens=2 delims==" %%V in ('findstr /b "__version__" hub\version.py') do set "VER=%%~V"
if not defined VER (
    echo Nie udalo sie odczytac wersji z hub\version.py
    exit /b 1
)
set "VER=%VER: =%"
set "VER=%VER:"=%"
echo Wersja: %VER%
"%ISCC%" /Q /DAppVersion=%VER% "installer\ai-game-hub.iss" || exit /b 1
echo.
echo Gotowe: dist_installer\
