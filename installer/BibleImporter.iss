; Windows installer for Bible Importer (Inno Setup 6). Built by the "Build the Bible Importer app" workflow:
;   iscc /DAppVersion=1.0.0 installer\BibleImporter.iss      (after: pyinstaller bible_gui.spec)
; It installs the app folder made by PyInstaller (dist\BibleImporter), with a Start-menu entry and an uninstaller.
; No administrator is needed: it installs for this user only, unless the person chooses "for all users".
; The saved Bibles and the list (%APPDATA%\Bible Importer) are never removed by the uninstaller.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "Bible Importer"
#define AppExe "BibleImporter.exe"

[Setup]
; (the AppId must never change: Windows uses it to find an earlier version to update or remove)
AppId={{6E2C1B8A-4D7F-4C3E-9A51-2F0B7D9E3C41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Bible Importer
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\Resources\icon\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir=..\dist-installer
OutputBaseFilename=BibleImporter-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\BibleImporter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; an older version's program files (never the saved Bibles, which are not in this folder)
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
