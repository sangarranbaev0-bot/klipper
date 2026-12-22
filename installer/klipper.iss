; Установщик Клиппера для Windows (Inno Setup). Собирается в GitHub Actions.
#define AppVer GetEnv("KLIPPER_VERSION")
[Setup]
AppId={{6E1B3C0A-5D7E-4A1B-9C0D-4B6F2A7E91C3}
AppName=Клиппер
AppVersion={#AppVer}
DefaultDirName={localappdata}\Programs\Klipper
DefaultGroupName=Клиппер
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Klipper-Setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern dark
WizardImageFile=side.bmp
WizardSmallImageFile=small.bmp
SetupIconFile=icon.ico
DisableWelcomePage=no
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
AppPublisher=Клиппер
UninstallDisplayIcon={app}\Klipper.exe
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktop"; Description: "Ярлык на рабочем столе"
Name: "autostart"; Description: "Запускать вместе с Windows"; Flags: unchecked

[Files]
Source: "..\dist\Klipper\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Клиппер"; Filename: "{app}\Klipper.exe"
Name: "{group}\Удалить Клиппер"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Клиппер"; Filename: "{app}\Klipper.exe"; Tasks: desktop

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Klipper"; ValueData: """{app}\Klipper.exe"""; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Klipper.exe"; Description: "Запустить Клиппер"; Flags: nowait postinstall skipifsilent
