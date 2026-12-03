; Inno Setup script: per-user install (no admin rights), Start menu entry, optional PATH entry.
#ifndef Version
  #define Version "0.0.0"
#endif

[Setup]
AppId={{6D7A1C2E-7B1F-4A5E-9E0C-2F3A6B9C1D11}
AppName=Terminal IDEA
AppVersion={#Version}
AppPublisher=BooperFlow
AppPublisherURL=https://github.com/BooperFlow/terminal-idea
DefaultDirName={localappdata}\Programs\Terminal IDEA
DefaultGroupName=Terminal IDEA
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=TerminalIDEA-Setup-x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\..\build\terminal-idea.ico
UninstallDisplayIcon={app}\tidea.exe
ChangesEnvironment=yes
CloseApplications=yes
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "addtopath"; Description: "Add the 'tidea' command to PATH"; Flags: checkedonce
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\..\dist\tidea\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{autoprograms}\Terminal IDEA"; Filename: "{app}\tidea.exe"; WorkingDir: "{userdocs}"
Name: "{autodesktop}\Terminal IDEA"; Filename: "{app}\tidea.exe"; WorkingDir: "{userdocs}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; \
    Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\tidea.exe"; Description: "Start Terminal IDEA"; Flags: nowait postinstall skipifsilent shellexec

[Code]
function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    Paths := '';
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;
