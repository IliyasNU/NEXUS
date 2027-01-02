; The installer of NEXUS 2: for this user only, without administrator rights.
;
; Every build gets a folder of its own. So an update does not have to end the agents that work: their hosts stay in the old
; folder, and the new service finds them (С2). What is old and not used any more goes with the next update.
#ifndef Version
  #define Version "2.0.0"
#endif
#ifndef Number
  #define Number "1"
#endif

[Setup]
AppId={{6E1B6C5E-5C0B-4D0B-9F0E-2A4E7E0C2B52}
AppName=NEXUS
AppVersion={#Version}
AppPublisher=NEXUS
DefaultDirName={localappdata}\Programs\NEXUS2
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
OutputDir=out
OutputBaseFilename=NEXUS-Setup-{#Number}
SetupIconFile=out\NEXUS2.ico
UninstallDisplayIcon={app}\{#Version}-{#Number}\NEXUS2.exe
UninstallDisplayName=NEXUS
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Files]
Source: "out\app\*"; DestDir: "{app}\{#Version}-{#Number}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\{code:IconName}"; Filename: "{app}\{#Version}-{#Number}\NEXUS2.exe"; AppUserModelID: "IliyasNU.NEXUS2"
Name: "{userdesktop}\{code:IconName}"; Filename: "{app}\{#Version}-{#Number}\NEXUS2.exe"; AppUserModelID: "IliyasNU.NEXUS2"; Tasks: desktop

[Tasks]
Name: "desktop"; Description: "Значок на рабочем столе"

[Run]
Filename: "{app}\{#Version}-{#Number}\NEXUS2.exe"; Description: "Открыть NEXUS"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
const
  Beside = 'NEXUS (новый)';

{ NEXUS 1 may be installed as well, with icons called NEXUS. They are not ours and stay as they are. }
function IconName(Unused: String): String;
begin
  Result := 'NEXUS';
  if GetPreviousData('Icon', '') = Result then
    Exit;
  if FileExists(ExpandConstant('{userdesktop}\NEXUS.lnk')) or FileExists(ExpandConstant('{userprograms}\NEXUS.lnk')) then
    Result := Beside;
end;

procedure RegisterPreviousData(Key: Integer);
begin
  SetPreviousData(Key, 'Icon', IconName(''));
end;

procedure Finish(Name: String);
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM ' + Name, '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

{ The window and the service may be ended at any moment: everything is on the disk. The agents go on. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Finish('NEXUS2.exe');
  Finish('nexus2-service.exe');
  Result := '';
end;

procedure RemoveOldBuilds;
var
  Found: TFindRec;
  Folder: String;
begin
  if FindFirst(ExpandConstant('{app}\*'), Found) then
  try
    repeat
      Folder := ExpandConstant('{app}\') + Found.Name;
      if (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Pos('2.', Found.Name) = 1)
        and (Found.Name <> '{#Version}-{#Number}')
        and ((not FileExists(Folder + '\nexus2-host.exe')) or DeleteFile(Folder + '\nexus2-host.exe')) then
        DelTree(Folder, True, True, True);
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

procedure CurStepChanged(Step: TSetupStep);
begin
  { NEXUS 1 has gone since the last time: the name is free now. }
  if (Step = ssInstall) and (GetPreviousData('Icon', '') = Beside) and (IconName('') <> Beside) then
  begin
    DeleteFile(ExpandConstant('{userdesktop}\') + Beside + '.lnk');
    DeleteFile(ExpandConstant('{userprograms}\') + Beside + '.lnk');
  end;
  if Step = ssPostInstall then RemoveOldBuilds;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
  begin
    Finish('NEXUS2.exe');
    Finish('nexus2-service.exe');
    Finish('nexus2-host.exe');
    Sleep(500);
  end;
  if (Step = usPostUninstall) and not UninstallSilent then
    MsgBox('NEXUS удалён. Ваши чаты остались в папке' + #13#10 + ExpandConstant('{localappdata}\NEXUS2') + #13#10 +
      'Если они больше не нужны, удалите её сами.', mbInformation, MB_OK);
end;
