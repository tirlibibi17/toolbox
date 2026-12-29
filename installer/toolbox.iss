; Inno Setup 6 script for Toolbox.
; Built by GitHub Actions:  iscc /DMyAppVersion=1.2.3 installer\toolbox.iss
; Expects dist\Toolbox.exe (PyInstaller output) and icons\toolbox.ico.

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#define MyAppName "Toolbox"
#define MyAppExe "Toolbox.exe"
#define MyAppUrl "https://github.com/tirlibibi17/toolbox"
; Same value the app writes when "Start with Windows" is ticked in its menu
#define RunValue "Toolbox"

[Setup]
AppId={{20D36C76-C6A2-40A0-9684-E1F3FC959B9B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=tirlibibi17
AppPublisherURL={#MyAppUrl}
AppSupportURL={#MyAppUrl}/issues
AppUpdatesURL={#MyAppUrl}/releases
; Per-user install by default: no admin rights needed (works on locked-down PCs).
; The first page lets an admin choose "all users" instead.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\Toolbox
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
SetupIconFile=..\icons\toolbox.ico
UninstallDisplayIcon={app}\{#MyAppExe}
UninstallDisplayName={#MyAppName}
OutputDir=..\dist
OutputBaseFilename=Toolbox-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[CustomMessages]
english.StartupTask=Start Toolbox with Windows
french.StartupTask=Démarrer Toolbox avec Windows
english.DesktopTask=Create a desktop shortcut
french.DesktopTask=Créer un raccourci sur le bureau
english.LaunchApp=Start Toolbox now
french.LaunchApp=Lancer Toolbox maintenant

[Tasks]
Name: "startup"; Description: "{cm:StartupTask}"
Name: "desktopicon"; Description: "{cm:DesktopTask}"; Flags: unchecked

[Files]
Source: "..\dist\{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Registry]
; Per-user startup entry, the same one the tray menu toggles
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#RunValue}"; ValueData: """{app}\{#MyAppExe}"" --tray"; Tasks: startup

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
; After an update started from the app ("Check for updates"): silent install,
; then start the app again
Filename: "{app}\{#MyAppExe}"; Parameters: "--tray"; Flags: nowait runasoriginaluser; Check: ShouldRelaunch

[Code]
// /RELAUNCH=1 is passed by the shared updater when the app installs its own update
function ShouldRelaunch(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

procedure StopRunningApp();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExe}', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningApp();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // Unticking the task on an upgrade turns "Start with Windows" off
  if (CurStep = ssPostInstall) and not WizardIsTaskSelected('startup') then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#RunValue}');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopRunningApp();
    // Remove the startup entry even if it was turned on from the tray menu.
    // The settings folder %APPDATA%\Toolbox is kept.
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', '{#RunValue}');
  end;
end;
