; Inno Setup script: per-user install (no admin rights), Start menu entry, optional PATH entry, and a page that asks
; which programming languages to install (tidea.exe downloads them). Silent: /LANGUAGES=java,python (default: none, so
; updates do not download anything).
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
ShowLanguageDialog=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
en.AddToPath=Add the 'tidea' command to PATH
ru.AddToPath=Добавить команду tidea в PATH
en.DesktopIcon=Create a desktop shortcut
ru.DesktopIcon=Создать ярлык на рабочем столе
en.StartNow=Start Terminal IDEA
ru.StartNow=Запустить Terminal IDEA
en.LangTitle=Programming languages
ru.LangTitle=Языки программирования
en.LangText=Which languages do you want to use?
ru.LangText=Какие языки вы хотите использовать?
en.LangHint=Setup downloads and installs the compilers and runtimes of the selected languages. Windows may ask for permission. You can add more later by running Setup again.
ru.LangHint=Программа установки сама скачает и установит всё нужное для выбранных языков. Windows может запросить разрешение. Добавить языки можно и позже, запустив установку ещё раз.
en.LangInstalled=%1 — already installed
ru.LangInstalled=%1 — уже установлено
en.LangAsm=Assembly (NASM)
ru.LangAsm=Ассемблер (NASM)
en.LangRunning=Downloading and installing the selected languages…
ru.LangRunning=Скачивание и установка выбранных языков…
en.LangFailed=Some languages could not be installed. Terminal IDEA itself works; run Setup again to retry.
ru.LangFailed=Не все языки удалось установить. Сама Terminal IDEA работает; чтобы повторить, запустите установку ещё раз.

[Tasks]
Name: "addtopath"; Description: "{cm:AddToPath}"; Flags: checkedonce
Name: "desktopicon"; Description: "{cm:DesktopIcon}"; Flags: unchecked

[Files]
Source: "..\..\dist\tidea\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{autoprograms}\Terminal IDEA"; Filename: "{app}\tidea.exe"; WorkingDir: "{userdocs}"
Name: "{autodesktop}\Terminal IDEA"; Filename: "{app}\tidea.exe"; WorkingDir: "{userdocs}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; \
    Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\tidea.exe"; Description: "{cm:StartNow}"; Flags: nowait postinstall skipifsilent shellexec

[Code]
const
  LangCount = 8;

var
  LangPage: TInputOptionWizardPage;
  LangKeys: array[0..LangCount - 1] of string;

function InPath(Exe: string): Boolean;
var
  Found: string;
begin
  Found := FileSearch(Exe, GetEnv('PATH'));
  { the python.exe in WindowsApps only opens the Microsoft Store }
  Result := (Found <> '') and (Pos('WINDOWSAPPS', Uppercase(Found)) = 0);
end;

procedure AddLanguage(Index: Integer; Key, Title: string; Present: Boolean);
begin
  LangKeys[Index] := Key;
  if Present then
    Title := FmtMessage(CustomMessage('LangInstalled'), [Title]);
  LangPage.Add(Title);
  LangPage.Values[Index] := Present or (Key = 'java');
  if Present then
    LangPage.CheckListBox.ItemEnabled[Index] := False;
end;

procedure InitializeWizard;
begin
  LangPage := CreateInputOptionPage(wpSelectTasks, CustomMessage('LangTitle'), CustomMessage('LangText'),
    CustomMessage('LangHint'), False, False);
  AddLanguage(0, 'java', 'Java', InPath('javac.exe') or RegKeyExists(HKLM64, 'SOFTWARE\Eclipse Adoptium\JDK'));
  AddLanguage(1, 'python', 'Python', InPath('python.exe'));
  AddLanguage(2, 'cpp', 'C / C++', InPath('g++.exe'));
  AddLanguage(3, 'javascript', 'JavaScript / TypeScript', InPath('node.exe'));
  AddLanguage(4, 'kotlin', 'Kotlin', InPath('kotlinc.bat') or FileExists(ExpandConstant('{localappdata}\Programs\kotlinc\bin\kotlinc.bat')));
  AddLanguage(5, 'go', 'Go', InPath('go.exe'));
  AddLanguage(6, 'rust', 'Rust', InPath('rustc.exe'));
  AddLanguage(7, 'asm', CustomMessage('LangAsm'), InPath('nasm.exe'));
end;

function SelectedLanguages: string;
var
  I: Integer;
begin
  Result := ExpandConstant('{param:LANGUAGES|}');
  if WizardSilent or (Result <> '') then
    Exit;
  for I := 0 to LangCount - 1 do
    if LangPage.Values[I] and LangPage.CheckListBox.ItemEnabled[I] then
    begin
      if Result <> '' then
        Result := Result + ',';
      Result := Result + LangKeys[I];
    end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Langs, Args: string;
  Code, Show: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Langs := SelectedLanguages;
  if Langs = '' then
    Exit;
  WizardForm.StatusLabel.Caption := CustomMessage('LangRunning');
  Args := '--install-languages "' + Langs + '"';
  Show := SW_HIDE;
  if not WizardSilent then
  begin
    Args := Args + ' --wait';          { an error stays readable until Enter }
    Show := SW_SHOWNORMAL;
  end;
  if not Exec(ExpandConstant('{app}\tidea.exe'), Args, '', Show, ewWaitUntilTerminated, Code) then
    Code := -1;
  Log('tidea ' + Args + ' -> ' + IntToStr(Code));
  if Code <> 0 then
    SuppressibleMsgBox(CustomMessage('LangFailed'), mbInformation, MB_OK, IDOK);
end;

function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    Paths := '';
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;
