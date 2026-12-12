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
zh.OpenSettings=開啟設定（快速設定）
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
; start via File Explorer: when the installer itself runs as administrator, runasoriginaluser is still administrator,
; running the launcher with administrator rights would make normal programs fail to connect
Filename: "{win}\explorer.exe"; Parameters: """{app}\PIMELauncher.exe"""; Flags: nowait runasoriginaluser
Filename: "{app}\monkime\python\pythonw.exe"; Parameters: "-X utf8 -m monkime.pime.settings_ui --page 快速設定"; WorkingDir: "{app}\monkime"; Description: "{cm:OpenSettings}"; Flags: postinstall nowait skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\keyboard.ps1"" -Remove"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveKeyboard"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM PIMELauncher.exe"; Flags: runhidden waituntilterminated; RunOnceId: "StopLauncher"
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -Command ""Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden waituntilterminated; RunOnceId: "StopBackend"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\monkime\app\src\monkime\__pycache__"

[Code]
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
  if (Result = '') and FileExists(Dir + '\Uninstall.exe') then
    Result := Dir + '\Uninstall.exe';
  if Result <> '' then
    Dir := ExtractFileDir(Result);
end;

{ Removes the official PIME after asking (a silent install does not remove it: it stops with a message). Result: '' or why the installation cannot go on }
function RemoveOfficialPime(): String;
var
  Uninstaller, Dir: String;
  Code: Integer;
begin
  Result := '';
  Uninstaller := OfficialPimeUninstaller(Dir);
  if Uninstaller = '' then
    Exit;
  if SuppressibleMsgBox(CustomMessage('PimeFound'), mbConfirmation, MB_YESNO, IDNO) <> IDYES then begin
    Result := CustomMessage('PimeKept');
    Exit;
  end;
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
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM PIMELauncher.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process python,pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like ''' +
    ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

{ update: the old DLL is loaded by programs still open, so it cannot be overwritten but can be renamed; the new one is installed as usual and the old one is deleted later }
procedure SetAsideDll(const Arch: String);
var
  Dll: String;
  Found: TFindRec;
begin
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
  if FileExists(Dll) and not DeleteFile(Dll) then
    RenameFile(Dll, Dll + '.old-' + GetDateTimeString('yyyymmddhhnnss', #0, #0));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := RemoveOfficialPime();
  if Result <> '' then
    Exit;
  if OtherUsersTyping() and (SuppressibleMsgBox(CustomMessage('OtherUsers'), mbConfirmation, MB_YESNO, IDYES) <> IDYES) then begin
    Result := CustomMessage('OtherUsersKept');
    Exit;
  end;
  StopRunning();
  SetAsideDll('x64');
  SetAsideDll('x86');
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
