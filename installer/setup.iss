; build.ps1 から /DAppVersion=x.y.z 付きで呼ばれる
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppExe "ScreenRecorder.exe"

[Setup]
AppId={{B7E0C3D2-41A6-4C1E-9F57-2A8D6E3B5C14}
AppName=画面録画
AppVersion={#AppVersion}
AppVerName=画面録画 {#AppVersion}
AppPublisher=画面録画
AppPublisherURL=https://github.com/hidetako/screen-recorder
PrivilegesRequired=lowest
DefaultDirName={userpf}\ScreenRecorder
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=ScreenRecorder-Setup-{#AppVersion}
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 録画中の強制終了を避けるため、起動中なら閉じるよう案内する
AppMutex=ScreenRecorderAppMutex
MinVersion=10.0.18362
; 発行元の署名(CI だけ)。インストーラーとアンインストーラーの両方に付く。発行元名は証明書から表示される
#ifdef SignToolName
SignTool={#SignToolName}
SignedUninstaller=yes
#endif

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; 更新時に古い部品を残さない
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\ScreenRecorder\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\画面録画"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{userdesktop}\画面録画"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "画面録画 を起動する"; Flags: nowait postinstall skipifsilent
