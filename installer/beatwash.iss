; Inno Setup script for the one-click Beatwash installer.
; Built by .github/workflows/release.yml after PyInstaller has made dist\Beatwash:
;   iscc /DAppVersion=0.2.0 installer\beatwash.iss
; Installs for the current user only, so it needs no administrator password.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6B3E1F0A-4C2D-4E8B-9B57-2F1C9D0B7A31}
AppName=Beatwash
AppVersion={#AppVersion}
AppPublisher=Beatwash
AppPublisherURL=https://github.com/devtmack/Beatwash
AppCopyright=Free software under the GNU GPL v3 or later
DefaultDirName={autopf}\Beatwash
DefaultGroupName=Beatwash
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Beatwash-Setup-{#AppVersion}
SetupIconFile=beatwash.ico
LicenseFile=..\LICENSE
UninstallDisplayIcon={app}\Beatwash.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Put Beatwash on the desktop"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start Beatwash when I sign in to Windows"; GroupDescription: "Gig laptop:"; Flags: unchecked

[Files]
Source: "..\dist\Beatwash\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"
Source: "..\THIRD_PARTY.md"; DestDir: "{app}"; DestName: "THIRD_PARTY.txt"

[Icons]
Name: "{group}\Beatwash"; Filename: "{app}\Beatwash.exe"
Name: "{group}\Beatwash (simulator, no cable)"; Filename: "{app}\Beatwash.exe"; Parameters: "--sim"
Name: "{group}\Beatwash hardware check"; Filename: "{app}\Beatwash.exe"; Parameters: "--check"
Name: "{group}\Beatwash licence"; Filename: "{app}\LICENSE.txt"
Name: "{group}\Uninstall Beatwash"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Beatwash"; Filename: "{app}\Beatwash.exe"; Tasks: desktopicon
Name: "{userstartup}\Beatwash"; Filename: "{app}\Beatwash.exe"; Tasks: autostart

[Run]
Filename: "{app}\Beatwash.exe"; Description: "Start Beatwash now"; Flags: nowait postinstall skipifsilent

[Messages]
FinishedLabel=Beatwash is installed.%n%nThe USB-DMX cable's driver comes from Windows Update the first time you plug it in; give it a minute. When Windows Firewall asks about Beatwash, allow Private networks so the XDJ-XZ and the iPad can reach it.
