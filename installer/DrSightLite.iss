; Inno Setup 6 script for Dr Sight Lite (Self-Contained Pure-CPU Windows Installer)
#define MyAppName "Dr Sight Lite"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Dr Sight Lite Open Source"
#define MyAppURL "https://github.com/leon80148/dr-sight-lite"

[Setup]
AppId={{7B2E41F8-4C3A-4F6D-9B2E-1A8C5D6E7F90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\DrSightLite
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
LicenseFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=DrSightLite-{#MyAppVersion}-Windows-Setup
Compression=lzma2/fast
SolidCompression=no
DiskSpanning=no
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName} 糖眼醫助 {#MyAppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut for Dr Sight Lite (建立桌面捷徑)"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\build_stage\DrSightLite\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Dr Sight Lite 糖眼醫助"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DrSightLite.vbs"""; WorkingDir: "{app}"; Comment: "啟動 Dr Sight Lite 糖眼醫助"
Name: "{group}\Dr Sight Lite 糖眼醫助 (區網分享模式 LAN)"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DrSightLite_LAN.vbs"""; WorkingDir: "{app}"; Comment: "開啟區網存取 (0.0.0.0:8765)"
Name: "{group}\停止 Dr Sight Lite 糖眼醫助"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Stop_DrSightLite.vbs"""; WorkingDir: "{app}"
Name: "{group}\模型資訊卡 (MODEL_CARD)"; Filename: "{app}\MODEL_CARD.md"
Name: "{group}\解除安裝 Dr Sight Lite 糖眼醫助"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Dr Sight Lite 糖眼醫助"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DrSightLite.vbs"""; WorkingDir: "{app}"; Tasks: desktopicon; Comment: "啟動 Dr Sight Lite 糖眼醫助"

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DrSightLite.vbs"""; Description: "立即啟動 Dr Sight Lite 糖眼醫助（開啟瀏覽器）"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\Stop_DrSightLite.ps1"""; Flags: runhidden
