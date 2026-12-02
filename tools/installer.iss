; 수식 탱크 대전 설치 프로그램 (Inno Setup 6, S-065). 직접 부르지 말고 tools/build_exe.py --installer로 빌드한다.
;
; - dist/TankFormula.exe(파일 하나짜리 게임)를 설치하고 바탕화면과 시작 메뉴에 바로가기를 만든다.
; - 설치 위치는 사용자 폴더(%LOCALAPPDATA%\Programs\TankFormula). 관리자 권한을 묻지 않고,
;   게임이 exe 옆에 data/와 logs/를 쓰므로 Program Files(쓰기 금지)에 두면 안 된다.
; - 제거하면 exe, 바로가기, exe 옆 data/와 logs/까지 지운다.
;
; build_exe.py가 넘기는 값: /DAppVersion=<커밋> /DSourceExe=<exe 경로> /DOutputDir=<dist>

#ifndef AppVersion
  #define AppVersion "dev"
#endif
#ifndef SourceExe
  #define SourceExe "..\dist\TankFormula.exe"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
; AppId는 바꾸지 않는다 (바꾸면 업데이트 설치가 다른 프로그램으로 취급된다)
AppId={{6F1C2B7A-4E2D-4B8E-9C61-0A3F5D7E2B91}
AppName=수식 탱크 대전
AppVersion={#AppVersion}
AppPublisher=zeka0228
DefaultDirName={localappdata}\Programs\TankFormula
DefaultGroupName=수식 탱크 대전
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=TankFormula-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\TankFormula.exe
UninstallDisplayName=수식 탱크 대전
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 게임이 켜져 있으면 덮어쓸 수 없다. 파일 하나짜리 exe는 창 없는 실행기 프로세스가 하나 더 있어서
; Restart Manager가 정상 종료를 못 시키는 일이 있다 (2026-12-02 확인, B-023). 강제로 닫고, [Code]에서 한 번 더 끈다
CloseApplications=force
RestartApplications=no

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Files]
Source: "{#SourceExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; 바탕화면 바로가기는 항상 만든다 (사용자 요청). 시작 메뉴에는 게임과 제거
Name: "{autodesktop}\수식 탱크 대전"; Filename: "{app}\TankFormula.exe"; WorkingDir: "{app}"
Name: "{autoprograms}\수식 탱크 대전"; Filename: "{app}\TankFormula.exe"; WorkingDir: "{app}"
Name: "{autoprograms}\수식 탱크 대전 제거"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\TankFormula.exe"; Description: "지금 게임 실행"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"
Type: filesandordirs; Name: "{app}\logs"

[Code]
// B-031: 게임 안 업데이트로 켜진 설치 프로그램은 옛 게임(PyInstaller 파일 하나짜리)의 _PYI_* 환경 변수를 물려받는다.
// 그대로 끝 화면의 '지금 게임 실행'을 하면 새 게임이 지워진 옛 임시 폴더(_MEIxxxx)의 python311.dll을 찾다 멈춘다.
// 이 값을 켜면 PyInstaller 실행기가 물려받은 값을 무시하고 새로 시작한다. v1.1~v1.2 게임의 업데이트도 이것으로 막는다
function SetEnvironmentVariable(lpName, lpValue: String): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function InitializeSetup(): Boolean;
begin
  SetEnvironmentVariable('PYINSTALLER_RESET_ENVIRONMENT', '1');
  Result := True;
end;

// 설치·제거 전에 남아 있는 게임 프로세스를 끈다 (B-023). 실패해도 설치는 계속한다
procedure KillGame();
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM TankFormula.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  KillGame();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  KillGame();
  Result := True;
end;
