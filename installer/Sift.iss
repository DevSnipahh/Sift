#ifndef Payload
#define Payload "..\dist"
#endif
#define Version "2.0.0"
[Setup]
AppId={{BB036FF9-F43B-44EB-9B22-0BF4E6952352}
AppName=Sift
AppVersion={#Version}
AppPublisher=DevSnipahh
AppPublisherURL=https://github.com/DevSnipahh/Sift
AppSupportURL=https://github.com/DevSnipahh/Sift/issues
AppUpdatesURL=https://github.com/DevSnipahh/Sift/releases
DefaultDirName={localappdata}\Programs\Sift
DefaultGroupName=Sift
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=no
OutputDir={#Payload}
OutputBaseFilename=Sift-Setup
SetupIconFile=..\static\Sift.ico
UninstallDisplayIcon={app}\Sift.exe
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no
RestartApplications=no
VersionInfoVersion={#Version}.0
VersionInfoDescription=Sift for Windows

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#Payload}\Sift.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\Sift-notices.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"
Source: "..\extension\*"; DestDir: "{app}\extension"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Sift"; Filename: "{app}\Sift.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\Sift"; Filename: "{app}\Sift.exe"; Tasks: desktopicon
Name: "{userprograms}\Uninstall Sift"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\Sift.exe"; Description: "Open Sift"; Flags: nowait postinstall skipifsilent

[Messages]
ConfirmUninstall=Remove Sift and its program files?%n%nSaved searches, pictures and preferences will stay on this computer.
FinishedLabel=Setup has installed Sift. Sift 2 uses a separate library. To bring over older searches, close the previous version and follow the import steps in the user guide.
