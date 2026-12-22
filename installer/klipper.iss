; Установщик Клиппера для Windows (Inno Setup). Одно окно: запустил, подождал, программа открылась.
; Всё нужное (в том числе модель распознавания речи) уже внутри, после установки ничего не докачивается.
#define AppVer GetEnv("KLIPPER_VERSION")
[Setup]
AppId={{6E1B3C0A-5D7E-4A1B-9C0D-4B6F2A7E91C3}
AppName=Клиппер
AppVersion={#AppVer}
DefaultDirName={localappdata}\Programs\Klipper
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Klipper-Setup
Compression=lzma2/fast
SolidCompression=no
LZMAUseSeparateProcess=yes
WizardStyle=modern dark
WizardImageFile=side.bmp
WizardSmallImageFile=small.bmp
SetupIconFile=icon.ico
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
CloseApplications=yes
RestartApplications=no
AppPublisher=Клиппер
UninstallDisplayIcon={app}\Klipper.exe
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Messages]
russian.SetupAppTitle=Клиппер
russian.SetupWindowTitle=Установка Клиппера
russian.WizardInstalling=Устанавливаю Клиппер
russian.InstallingLabel=Подожди пару минут. Всё нужное уже внутри, после установки ничего докачивать не придётся. Программа откроется сама.

[Files]
Source: "..\dist\Klipper\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Клиппер"; Filename: "{app}\Klipper.exe"
Name: "{autodesktop}\Клиппер"; Filename: "{app}\Klipper.exe"
Name: "{autoprograms}\Удалить Клиппер"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\Klipper.exe"; Flags: nowait runasoriginaluser
