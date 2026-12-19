; Instalator AI Game Hub (Inno Setup 6). Budowanie: build_installer.bat (najpierw build_exe.bat).
;
; - instaluje do Program Files (raz okienko zgody administratora),
; - dodaje regułę zapory: telefony z sieci lokalnej (TCP 8001, tylko LocalSubnet) - bez pytań Windows,
; - dane każdego użytkownika (pamięć postaci, logi, ustawienia, gry) trafiają do %LOCALAPPDATA%\AI Game Hub,
; - wagi modeli NIE są w instalatorze: Hub czyta je z ich jedynego miejsca na dysku.

#define AppName "AI Game Hub"
; Wersja z hub\version.py - podaje ją build_installer.bat (/DAppVersion=…); ręcznie: ISCC /DAppVersion=1.6.0 ai-game-hub.iss
#ifndef AppVersion
  #error Podaj wersję: uruchom build_installer.bat albo ISCC /DAppVersion=X.Y.Z
#endif
#define AppExe "ai-game-hub.exe"
#define PhonePort "8001"
#define FwRule "AI Game Hub (telefony)"
; Folder z gotowym exe; inny podasz tak: ISCC /DSourceDir=..\dist_next\ai-game-hub ai-game-hub.iss
#ifndef SourceDir
  #define SourceDir "..\dist\ai-game-hub"
#endif

[Setup]
AppId={{6F1C2B7A-3D4E-4B8F-9A21-5C7D8E9F0A1B}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=AI Game Hub
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist_installer
OutputBaseFilename=AI-Game-Hub-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
CloseApplications=yes
SetupLogging=yes

[Languages]
Name: "pl"; MessagesFile: "compiler:Languages\Polish.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Bez plików konkretnego komputera: ustawień, danych, logów, gier i znacznika wersji przenośnej.
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; \
  Excludes: "\config.local.yaml,\portable.txt,\data\*,\logs\*,\games\*,\_keep\*"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Stara reguła (np. z poprzedniej wersji) - usuń, potem dodaj aktualną. Tylko sieć lokalna, tylko port dla telefonów.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#FwRule}"""; Flags: runhidden; StatusMsg: "Konfiguruję zaporę Windows…"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#FwRule}"" dir=in action=allow program=""{app}\{#AppExe}"" protocol=TCP localport={#PhonePort} remoteip=localsubnet profile=any"; Flags: runhidden; StatusMsg: "Konfiguruję zaporę Windows…"
; Start jako zwykły użytkownik (nie administrator), żeby dane trafiły do jego folderu.
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent runasoriginaluser
; Samoaktualizacja z Huba (tryb cichy): po instalacji uruchom nową wersję od razu
Filename: "{app}\{#AppExe}"; Parameters: "--after-update"; Flags: nowait runasoriginaluser; Check: WizardSilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#FwRule}"""; Flags: runhidden; RunOnceId: "DelFwRule"

[Code]
// Samoaktualizacja (tryb cichy): Hub zamyka się sam po uruchomieniu instalatora. Poczekaj, aż skończy (razem z procesami
// okna WebView2), zamiast pozwolić Windows zamknąć go na siłę - wymuszone zamknięcie zostawiało zablokowany profil okna
// i nowa wersja wisiała na ekranie startowym.
function HubStillRunning(): Boolean;
var
  Locator, Svc, Res: Variant;
begin
  Result := False;
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Svc := Locator.ConnectServer('.', 'root\CIMV2');
    Res := Svc.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name = ''{#AppExe}'' OR ' +
      '(Name = ''msedgewebview2.exe'' AND CommandLine LIKE ''%AI Game Hub%webview%'')');
    Result := Res.Count > 0;
  except
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  I: Integer;
begin
  Result := '';
  if WizardSilent then
  begin
    I := 0;
    while HubStillRunning() and (I < 60) do
    begin
      Sleep(500);
      I := I + 1;
    end;
  end;
end;

function InitializeSetup(): Boolean;
var
  Version: String;
begin
  Result := True;
  // Okno aplikacji potrzebuje WebView2 (jest w Windows 11 i w aktualnym Windows 10).
  if not (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version) or
          RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)) then
    MsgBox('Nie znaleziono Microsoft Edge WebView2 Runtime, którego potrzebuje okno aplikacji.' + #13#10 +
           'Zainstaluj go ze strony Microsoft (wyszukaj „WebView2 Runtime”), jeśli okno nie otworzy się po instalacji.',
           mbInformation, MB_OK);
end;
