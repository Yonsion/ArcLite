[Setup]
AppName=ArcLite 轻量地理数据台
AppVersion=1.0.0
DefaultDirName={autopf}\ArcLite
DefaultGroupName=ArcLite
OutputDir=..\release
OutputBaseFilename=ArcLite_Setup_v1.0
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
SetupIconFile=..\assets\app.ico

[Files]
Source: "..\dist\ArcLite\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Optional: place Microsoft's free accessdatabaseengine_X64.exe in ..\redist\ before compiling
Source: "..\redist\accessdatabaseengine_X64.exe"; DestDir: "{app}\redist"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{autodesktop}\ArcLite"; Filename: "{app}\ArcLite.exe"
Name: "{group}\ArcLite"; Filename: "{app}\ArcLite.exe"

[Run]
Filename: "{app}\redist\accessdatabaseengine_X64.exe"; Parameters: "/quiet"; StatusMsg: "正在配置 MDB 数据库支持组件..."; Flags: runhidden waituntilterminated skipifdoesntexist; Check: NeedAccessDriver
Filename: "{app}\ArcLite.exe"; Description: "立即启动 ArcLite"; Flags: nowait postinstall skipifsilent

[Code]
function NeedAccessDriver(): Boolean;
begin
  Result := not RegValueExists(
    HKLM64,
    'SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers',
    'Microsoft Access Driver (*.mdb, *.accdb)'
  );
end;
