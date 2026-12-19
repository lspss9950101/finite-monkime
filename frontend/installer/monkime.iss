; finite-monkime installer (Inno Setup 6). Do not compile directly: use scripts/build_installer.py, which prepares StageDir before calling ISCC.

#ifndef AppVersion
  #error Build with scripts/build_installer.py
#endif

#define AppName "有限猴子輸入法"
; PIME TSF's CLSID and the guid in ime.json (keyboard.ps1 has a copy too)
#define TextServiceClsid "{35F67E9D-A54D-4177-9697-8B0AB71A9E04}"

[Setup]
AppId={{9FCE8DA2-1DB0-41A2-9FA6-C000C4A27AB3}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=tragicDilemma
AppPublisherURL=https://github.com/lspss9950101/finite-monkime
DefaultDirName={autopf}\finite-monkime
DisableProgramGroupPage=yes
; not x64compatible: ARM64 programs could not load the x64 DLL, so typing would work in some programs only
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
PrivilegesRequired=admin
OutputDir={#OutputDir}
OutputBaseFilename=finite-monkime-setup-{#AppVersion}
SetupIconFile={#RepoDir}\frontend\pime\monkime\icon.ico
UninstallDisplayIcon={app}\monkime\input_methods\monkime\icon.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
LicenseFile={#RepoDir}\LICENSE

[Languages]
Name: "zh"; MessagesFile: "ChineseTraditional.isl"

[CustomMessages]
zh.AddKeyboard=加到「中文（台灣）」的鍵盤清單（Win＋空白鍵就能切換）
zh.QuickSetup=開始快速設定
zh.OpenSettings=開啟設定
zh.PimeFound=這台電腦裝了 PIME。有限猴子輸入法已經內建需要的 PIME 元件，兩者不能同時安裝。%n%n要先移除 PIME 再繼續嗎？（PIME 裡的其他輸入法也會一併移除）
zh.PimeRemoveFailed=PIME 沒有移除完成，請先從「設定 > 應用程式」移除 PIME 後再安裝。
zh.PimeKept=沒有移除 PIME，所以不能安裝。兩者共用同一個元件，不能同時存在。
zh.OtherUsers=這台電腦還有其他使用者登入中、正在用有限猴子輸入法。更新會停掉他們的輸入法，要重新登入才會恢復。%n%n要繼續嗎？
zh.OtherUsersKept=已取消。請等其他使用者登出後再安裝。
zh.SettingsShortcut=有限猴子輸入法 設定
zh.DiagShortcut=有限猴子輸入法 匯出診斷檔

[Tasks]
Name: "addkeyboard"; Description: "{cm:AddKeyboard}"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Excludes: "\x64\*,\x86\*"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#RepoDir}\frontend\installer\keyboard.ps1"; DestDir: "{app}"; Flags: ignoreversion
; TSF DLL: registered only after all files (backends.json, ime.json) are installed; DllRegisterServer scans the input method list
Source: "{#StageDir}\x64\PIMETextService.dll"; DestDir: "{app}\x64"; Flags: ignoreversion regserver 64bit
Source: "{#StageDir}\x86\PIMETextService.dll"; DestDir: "{app}\x86"; Flags: ignoreversion regserver 32bit

[Registry]
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "finite-monkime"; ValueData: """{app}\PIMELauncher.exe"""; Flags: uninsdeletevalue

[Icons]
Name: "{autoprograms}\{cm:SettingsShortcut}"; Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.settings_ui"; WorkingDir: "{app}\monkime"; IconFilename: "{app}\monkime\app\src\monkime\pime\ui\icon.ico"
Name: "{autoprograms}\{cm:DiagShortcut}"; Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.diagexport"; WorkingDir: "{app}\monkime"; IconFilename: "{app}\monkime\app\src\monkime\pime\ui\icon.ico"

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\keyboard.ps1"""; Flags: runhidden runasoriginaluser waituntilterminated; Tasks: addkeyboard; StatusMsg: "{cm:AddKeyboard}"
; PIMELauncher is started by StartLauncher (CurStepChanged), through File Explorer
; a first installation goes on to the quick setup; an update only offers the settings
Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.settings_ui --page 快速設定 --wait 20"; WorkingDir: "{app}\monkime"; Description: "{cm:QuickSetup}"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: IsFirstInstall
Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.settings_ui --wait 20"; WorkingDir: "{app}\monkime"; Description: "{cm:OpenSettings}"; Flags: postinstall unchecked nowait skipifsilent runasoriginaluser; Check: not IsFirstInstall
; an update from the settings window closes it (its files are replaced): open it again where it was, at 更新與診斷
Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.settings_ui --page 更新與診斷 --wait 30"; WorkingDir: "{app}\monkime"; Flags: nowait runasoriginaluser; Check: ReopenSettings

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\keyboard.ps1"" -Remove"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveKeyboard"
; learning data not yet written (at most the last seconds)
Filename: "{app}\monkime\python\python.exe"; Parameters: "-X utf8 -m monkime.pipe data.flush"; WorkingDir: "{app}\monkime"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "FlushBackend"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM PIMELauncher.exe"; Flags: runhidden waituntilterminated; RunOnceId: "StopLauncher"
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -Command ""Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden waituntilterminated; RunOnceId: "StopBackend"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\monkime\app\src\monkime\__pycache__"

[Code]
var
  { the DLLs of the installed version, moved aside during an update; put back if the installation does not finish }
  OldX64, OldX86: String;
  Installed: Boolean;
  Updating: Boolean;
  { the settings window was open when the files were about to be replaced (an update started from it) }
  SettingsWasOpen: Boolean;

{ the current process is in a job object: an in-app update from 0.2.0/0.2.1 started this installer as a child of the backend, inside
  PIMELauncher's job, which kills everything in it when StopRunning stops the launcher }
function IsProcessInJob(Process: THandle; Job: THandle; var InJob: BOOL): BOOL; external 'IsProcessInJob@kernel32.dll stdcall';
function GetCurrentProcess(): THandle; external 'GetCurrentProcess@kernel32.dll stdcall';

function InJob(): Boolean;
var
  B: BOOL;
begin
  Result := IsProcessInJob(GetCurrentProcess(), 0, B) and B;
end;

{ start the installer again through File Explorer, outside the job (like updater.py does from 0.2.2 on); this copy then quits.
  Only for a silent install (the in-app update); /OUTOFJOB keeps the new copy from doing it again }
function RestartOutsideJob(): Boolean;
var
  Cmd: String;
  Code: Integer;
begin
  Result := False;
  if (not WizardSilent) or (ExpandConstant('{param:OUTOFJOB|0}') = '1') or (not InJob()) then
    Exit;
  Cmd := ExpandConstant('{tmp}\..\monkime-install.cmd');
  if not SaveStringToFile(Cmd, '@start "" "' + ExpandConstant('{srcexe}') + '" /SILENT /SP- /NORESTART /OUTOFJOB=1 /LOG="' +
      ExpandConstant('{localappdata}') + '\finite-monkime-install.log"' + #13#10, False) then
    Exit;
  Result := Exec(ExpandConstant('{win}\explorer.exe'), '"' + Cmd + '"', '', SW_SHOWNORMAL, ewNoWait, Code);
  if Result then
    Log('Started again outside the job object: ' + Cmd);
end;

function InitializeSetup(): Boolean;
begin
  Result := not RestartOutsideJob();
end;

{ File Explorer starts it: when the installer runs as administrator, runasoriginaluser is still administrator, and a launcher with
  administrator rights would make normal programs fail to connect. If the original user's part of Setup is gone (killed with a job),
  the installer's own File Explorer call still hands it to the user's running File Explorer }
procedure StartLauncher();
var
  Code: Integer;
  Launcher: String;
begin
  Launcher := '"' + ExpandConstant('{app}\PIMELauncher.exe') + '"';
  if not ExecAsOriginalUser(ExpandConstant('{win}\explorer.exe'), Launcher, '', SW_SHOWNORMAL, ewNoWait, Code) then begin
    Log('Starting the launcher as the original user failed; asking File Explorer directly');
    Exec(ExpandConstant('{win}\explorer.exe'), Launcher, '', SW_SHOWNORMAL, ewNoWait, Code);
  end;
end;

function ReopenSettings(): Boolean;
begin
  Result := SettingsWasOpen and WizardSilent;
end;

function IsFirstInstall(): Boolean;
begin
  Result := not Updating;
end;

function OfficialPimeUninstaller(var Dir: String): String;
var
  Key: String;
begin
  Result := '';
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\PIME';
  if not RegQueryStringValue(HKLM64, Key, 'UninstallString', Result) then
    RegQueryStringValue(HKLM32, Key, 'UninstallString', Result);
  Result := RemoveQuotes(Result);
  Dir := ExpandConstant('{commonpf32}\PIME');
  { not registered: it only counts with its launcher; a removed PIME can leave Uninstall.exe behind }
  if (Result = '') and FileExists(Dir + '\Uninstall.exe') and FileExists(Dir + '\PIMELauncher.exe') then
    Result := Dir + '\Uninstall.exe';
  if Result <> '' then
    Dir := ExtractFileDir(Result);
end;

{ Removes the official PIME (the user has agreed). Result: '' or why the installation cannot go on }
function RemoveOfficialPime(const Uninstaller, Dir: String): String;
var
  Code: Integer;
begin
  Result := '';
  { NSIS uninstaller: _?= makes it run in place and wait for it to finish }
  Exec(Uninstaller, '/S _?=' + Dir, '', SW_HIDE, ewWaitUntilTerminated, Code);
  { run in place it does not delete itself: it failed if the registration is still there }
  if RegKeyExists(HKLM64, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\PIME') or
     RegKeyExists(HKLM32, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\PIME') then begin
    Result := CustomMessage('PimeRemoveFailed');
    Exit;
  end;
  DeleteFile(Dir + '\PIMELauncher.exe');
  DeleteFile(Dir + '\Uninstall.exe');
end;

{ Launchers of other signed-in users: taskkill stops them too, and they only start again at sign-in }
function OtherUsersTyping(): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "$me = (Get-Process -Id $PID).SessionId; exit @(Get-Process PIMELauncher -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.SessionId -ne $me -and $_.SessionId -ne 0 }).Count"', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code > 0);
end;

procedure StopRunning();
var
  Code: Integer;
  Python: String;
begin
  { let the backend write what it has learned; it only answers the user it belongs to. Gives up by itself if there is no answer }
  Python := ExpandConstant('{app}\monkime\python\python.exe');
  if FileExists(Python) and (not ExecAsOriginalUser(Python, '-X utf8 -m monkime.pipe data.flush', ExpandConstant('{app}\monkime'), SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0)) then
    Log('The backend did not confirm that it saved (not running, or an error)');
  { exit code: how many settings windows of this installation are open }
  SettingsWasOpen := Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "exit @(Get-CimInstance Win32_Process -Filter \"Name=''pythonw.exe''\" | Where-Object { $_.ExecutablePath -like ''' +
    ExpandConstant('{app}') + '\*'' -and $_.CommandLine -like ''*monkime.pime.settings_ui*'' }).Count"', '', SW_HIDE, ewWaitUntilTerminated, Code)
    and (Code > 0);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM PIMELauncher.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''' +
    ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

{ update: the old DLL is loaded by programs still open, so it cannot be overwritten but can be renamed; the new one is installed as usual and the old one is deleted later.
  Result: where the old one is now, or '' }
function SetAsideDll(const Arch: String): String;
var
  Dll: String;
  Found: TFindRec;
begin
  Result := '';
  Dll := ExpandConstant('{app}\') + Arch + '\PIMETextService.dll';
  { old DLL left by the last update: deleted if no program loads it }
  if FindFirst(Dll + '.old-*', Found) then begin
    try
      repeat
        DeleteFile(ExpandConstant('{app}\') + Arch + '\' + Found.Name);
      until not FindNext(Found);
    finally
      FindClose(Found);
    end;
  end;
  if FileExists(Dll) then begin
    Result := Dll + '.old-' + GetDateTimeString('yyyymmddhhnnss', #0, #0);
    if not RenameFile(Dll, Result) then
      Result := '';
  end;
end;

{ the installation failed or was cancelled after the old DLL was moved: without it no program could type. A cancelled installation also unregisters, so register again }
procedure PutBackDll(const Arch, Old: String; Is64: Boolean);
var
  Dll: String;
begin
  if (Old = '') or not FileExists(Old) then
    Exit;
  Dll := ExpandConstant('{app}\') + Arch + '\PIMETextService.dll';
  if FileExists(Dll) and not DeleteFile(Dll) then
    RenameFile(Dll, Dll + '.old-' + GetDateTimeString('yyyymmddhhnnss', #0, #0) + '-new');
  if not RenameFile(Old, Dll) then
    CopyFile(Old, Dll, False);
  try
    RegisterServer(Is64, Dll, False);
  except
    Log('Registering the previous DLL failed: ' + GetExceptionMessage);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin
    Installed := True;
    StartLauncher();
    if OldX64 <> '' then
      DeleteFile(OldX64);  { stays if a program still uses it; the next update deletes it }
    if OldX86 <> '' then
      DeleteFile(OldX86);
  end;
end;

procedure DeinitializeSetup();
begin
  if Installed or ((OldX64 = '') and (OldX86 = '')) then
    Exit;
  Log('The installation did not finish; putting the previous version''s DLLs back');
  PutBackDll('x64', OldX64, True);
  PutBackDll('x86', OldX86, False);
  if FileExists(ExpandConstant('{app}\PIMELauncher.exe')) then begin
    RegWriteStringValue(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Run', 'finite-monkime', '"' + ExpandConstant('{app}\PIMELauncher.exe') + '"');
    StartLauncher();
  end;
end;

{ all questions come first: whoever answers no keeps everything as it was. A silent install does not remove the official PIME: it stops with a message }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Uninstaller, Dir: String;
begin
  Result := '';
  Uninstaller := OfficialPimeUninstaller(Dir);
  if (Uninstaller <> '') and (SuppressibleMsgBox(CustomMessage('PimeFound'), mbConfirmation, MB_YESNO, IDNO) <> IDYES) then begin
    Result := CustomMessage('PimeKept');
    Exit;
  end;
  if OtherUsersTyping() and (SuppressibleMsgBox(CustomMessage('OtherUsers'), mbConfirmation, MB_YESNO, IDYES) <> IDYES) then begin
    Result := CustomMessage('OtherUsersKept');
    Exit;
  end;
  if Uninstaller <> '' then
    Result := RemoveOfficialPime(Uninstaller, Dir);
  if Result <> '' then
    Exit;
  Updating := FileExists(ExpandConstant('{app}\PIMELauncher.exe'));
  StopRunning();
  OldX64 := SetAsideDll('x64');
  OldX86 := SetAsideDll('x86');
end;

{ uninstalling does not require a reboot: a DLL that open programs load cannot be deleted but can be renamed. A copy that nobody loads is put in place,
  so Inno unregisters and deletes as usual; the renamed one, if it cannot be deleted, is deleted at the next boot (timestamped name, so files installed later are not deleted by mistake) }
function MoveFileEx(Existing: String; NewName: Cardinal; Flags: Cardinal): Boolean;
  external 'MoveFileExW@kernel32.dll stdcall uninstallonly';

procedure FreeDll(const Arch: String);
var
  Dll, Old: String;
begin
  Dll := ExpandConstant('{app}\') + Arch + '\PIMETextService.dll';
  Old := Dll + '.old-' + GetDateTimeString('yyyymmddhhnnss', #0, #0);
  if RenameFile(Dll, Old) then
    CopyFile(Old, Dll, False);
end;

procedure RemoveOldDlls(const Arch: String);
var
  Dir: String;
  Found: TFindRec;
begin
  Dir := ExpandConstant('{app}\') + Arch;
  if FindFirst(Dir + '\*.old-*', Found) then begin
    try
      repeat
        if not DeleteFile(Dir + '\' + Found.Name) then
          MoveFileEx(Dir + '\' + Found.Name, 0, 4);
      until not FindNext(Found);
    finally
      FindClose(Found);
    end;
  end;
  if not RemoveDir(Dir) and DirExists(Dir) then
    MoveFileEx(Dir, 0, 4);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then begin
    FreeDll('x64');
    FreeDll('x86');
  end else if CurUninstallStep = usPostUninstall then begin
    RemoveOldDlls('x64');
    RemoveOldDlls('x86');
    if not RemoveDir(ExpandConstant('{app}')) and DirExists(ExpandConstant('{app}')) then
      MoveFileEx(ExpandConstant('{app}'), 0, 4);
  end;
end;
