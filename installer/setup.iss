; Inštalátor pre Windows. Zostavuje ho build.ps1:  ISCC /DVersion=1.6.0 /DSource=<priečinok programu> /DOut=<kam> setup.iss
; Inštaluje sa len pre prihláseného používateľa, bez práv správcu. Nastavenia v %APPDATA%\WiFiShare sa nechávajú.
#define Name "Patrik's WiFi Share"
#define Exe "Patriks WiFi Share.exe"
; to isté meno do reťazcov v [Code], apostrof sa tam zdvojuje
#define NameInCode "Patrik''s WiFi Share"

[Setup]
AppId={{7A0C5B1E-3D94-4F6B-9B52-6E1C2A8F4D37}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=Patrik
AppPublisherURL=https://github.com/patrikporuban/patriks-wifi-share
AppSupportURL=https://github.com/patrikporuban/patriks-wifi-share/issues
VersionInfoVersion={#Version}
VersionInfoProductName={#Name}
VersionInfoProductVersion={#Version}
DefaultDirName={localappdata}\Programs\Patriks WiFi Share
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
SetupIconFile=..\wifishare\ui\icon.ico
UninstallDisplayIcon={app}\{#Exe}
; bežiaca appka drží svoje súbory a zatvorenie okna ju len schová, preto ju treba ukončiť
CloseApplications=force
RestartApplications=no
OutputDir={#Out}
OutputBaseFilename=Patriks-WiFi-Share-{#Version}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "sk"; MessagesFile: "compiler:Languages\Slovak.isl"
Name: "cs"; MessagesFile: "compiler:Languages\Czech.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; knižnice staršej verzie by inak ostali vedľa nových
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Exe}"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Exe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#Exe}"; Description: "{cm:LaunchProgram,{#Name}}"; Flags: nowait postinstall skipifsilent

[Code]
// Pri odinštalovaní sa siaha len na to, čo patrí tejto kópii. Kópia rozbalená zo zipu inde beží ďalej
// a jej spúšťanie s Windows aj Poslať do ostanú.
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

function Ours(Value: String): Boolean;
begin
  Result := Pos(Lowercase(ExpandConstant('{app}\{#Exe}')), Lowercase(Value)) > 0;
end;

procedure StopApp;
var
  Wmi, Found: Variant;
  I: Integer;
begin
  try
    Wmi := CreateOleObject('WbemScripting.SWbemLocator');
    Wmi := Wmi.ConnectServer('.', 'root\cimv2');
    Found := Wmi.ExecQuery('SELECT * FROM Win32_Process WHERE Name = "{#Exe}"');
    for I := 0 to Found.Count - 1 do
      // cesta cudzieho procesu nemusí byť čitateľná (Null)
      if not VarIsNull(Found.ItemIndex(I).ExecutablePath) then
        if Ours(Found.ItemIndex(I).ExecutablePath) then
          Found.ItemIndex(I).Terminate();
    Sleep(1000);
  except
    Log('Appku sa nepodarilo ukončiť: ' + GetExceptionMessage);
  end;
end;

procedure RemoveTraces;
var
  Value, Link: String;
  Shell, Shortcut: Variant;
begin
  if RegQueryStringValue(HKCU, RunKey, 'WiFiShare', Value) then
    if Ours(Value) then
      RegDeleteValue(HKCU, RunKey, 'WiFiShare');
  Link := ExpandConstant('{usersendto}\{#NameInCode}.lnk');
  if FileExists(Link) then
  try
    Shell := CreateOleObject('WScript.Shell');
    Shortcut := Shell.CreateShortcut(Link);
    if Ours(Shortcut.TargetPath) then
      DeleteFile(Link);
  except
    Log('Odkaz Poslať do sa nepodarilo skontrolovať: ' + GetExceptionMessage);
  end;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
  begin
    StopApp;
    RemoveTraces;
  end;
end;
