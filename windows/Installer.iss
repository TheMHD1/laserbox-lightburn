#define AppName "Laserbox for LightBurn"
#define AppFile "Laserbox for LightBurn.exe"
[Setup]
AppId={{DD0A789B-2C26-4230-8C5F-16A26B931B60}
AppName={#AppName}
AppVersion={#ProductVersion}
AppPublisher=Laserbox for LightBurn contributors
AppPublisherURL=https://github.com/TheMHD1/laserbox-lightburn
AppSupportURL=https://github.com/TheMHD1/laserbox-lightburn/issues
DefaultDirName={localappdata}\Programs\Laserbox for LightBurn
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#ReleaseDir}
OutputBaseFilename=Laserbox-Setup-x64
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppFile}
DisableProgramGroupPage=yes
DisableDirPage=no
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
LicenseFile={#SourceDirPath}\LICENSE.txt
AppMutex=Local\LaserboxLightBurnDesktop
[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked
[Files]
Source: "{#SourceDirPath}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppFile}"; WorkingDir: "{app}"
Name: "{group}\Windows guide"; Filename: "{app}\Start Here.html"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppFile}"; WorkingDir: "{app}"; Tasks: desktopicon
[Run]
Filename: "{app}\{#AppFile}"; Description: "Open Laserbox for LightBurn"; Flags: postinstall nowait skipifsilent unchecked
[Code]
function BridgeReadyToChange(const Folder, Action: String): Boolean;
var
  Python: String;
  Status: Integer;
begin
  Python := AddBackslash(Folder) + 'runtime\python.exe';
  Result := True;
  if FileExists(AddBackslash(Folder) + 'runtime\laserbox-bundle.txt') then begin
    Result := Exec(Python, '-I -B -X utf8 -m laserbox.desktop ' + Action,
                   Folder, SW_HIDE, ewWaitUntilTerminated, Status);
    if Result then Result := Status = 0;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not BridgeReadyToChange(ExpandConstant('{app}'), 'install-check') then
    Result := 'Finish any active work and close the idle bridge and launcher before updating.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := not CheckForMutexes('Local\LaserboxLightBurnDesktop');
  if Result then Result := BridgeReadyToChange(ExpandConstant('{app}'), 'unregister');
  if not Result then
    SuppressibleMsgBox('Finish any active work and close the idle bridge and launcher before uninstalling.',
                       mbError, MB_OK, IDOK);
end;
