#ifndef MyAppVersion
  #define MyAppVersion "0.6.0"
#endif

#define MyAppName "AAF to RPP"
#define PythonVersion "3.11.9"
#define PythonInstaller "python-3.11.9-amd64.exe"
#define PythonUrl "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"
#define PythonSha256 "5ee42c4eee1e6b4464bb23722f90b45303f79442df63083f05322f1785f5fdde"

[Setup]
AppId={{1A8C870E-57C5-4C01-9DA5-42FBB126D1CC}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=pereponkin
AppPublisherURL=https://github.com/pereponkin/aaf-to-rpp
AppSupportURL=https://github.com/pereponkin/aaf-to-rpp/issues
AppUpdatesURL=https://github.com/pereponkin/aaf-to-rpp/releases
LicenseFile=..\LICENSE
DefaultDirName={userappdata}\REAPER\Scripts\AAF to RPP
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=AAF-to-RPP-Setup-Windows-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName}
CloseApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Files]
Source: "setup_environment.ps1"; Flags: dontcopy noencryption
Source: "..\aaf_reader.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\aaf_to_rpp.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\aaf_to_rpp_lib.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\media_resolver.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\rpp_writer.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\timeline_normalizer.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\reaper\AAF to RPP - Convert AAF to standalone project.lua"; DestDir: "{app}\reaper"; Flags: ignoreversion
Source: "setup_environment.ps1"; DestDir: "{app}\installer"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\AAF to RPP\Инструкция"; Filename: "{app}\README.md"
Name: "{autoprograms}\AAF to RPP\Удалить AAF to RPP"; Filename: "{uninstallexe}"

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\installer\setup_environment.ps1"" -Mode Unregister -ReaperResource ""{userappdata}\REAPER"" -LogPath ""{localappdata}\AAF to RPP\setup.log"""; Flags: runhidden waituntilterminated; RunOnceId: "RemoveReaperAction"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: files; Name: "{app}\runtime.ini"
Type: files; Name: "{localappdata}\AAF to RPP\setup.log"
Type: dirifempty; Name: "{localappdata}\AAF to RPP"

[Code]
var
  HelperPath: String;
  DetectResultPath: String;
  OperationResultPath: String;
  SetupLogPath: String;
  ReaperResource: String;
  PythonExe: String;
  PythonVersionFound: String;
  Pyaaf2VersionFound: String;
  RuntimeConsent: Boolean;
  Prepared: Boolean;
  ConfigurationSucceeded: Boolean;

function ReadResultValue(const FileName, Key: String): String;
var
  Lines: TArrayOfString;
  I: Integer;
  Prefix: String;
begin
  Result := '';
  Prefix := Key + '=';
  if not LoadStringsFromFile(FileName, Lines) then
    exit;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    if Pos(Prefix, Lines[I]) = 1 then
    begin
      Result := Copy(Lines[I], Length(Prefix) + 1, MaxInt);
      exit;
    end;
  end;
end;

function PowerShellParameters(
  const ScriptPath, Mode, ResultPath, AppPath, PythonPath: String
): String;
begin
  Result := '-NoProfile -ExecutionPolicy Bypass -File ' + AddQuotes(ScriptPath) +
    ' -Mode ' + Mode +
    ' -ReaperResource ' + AddQuotes(ReaperResource) +
    ' -ResultPath ' + AddQuotes(ResultPath) +
    ' -LogPath ' + AddQuotes(SetupLogPath);
  if AppPath <> '' then
    Result := Result + ' -AppDir ' + AddQuotes(AppPath);
  if PythonPath <> '' then
    Result := Result + ' -PythonExe ' + AddQuotes(PythonPath);
end;

function RunHelper(
  const ScriptPath, Mode, ResultPath, AppPath, PythonPath: String
): Boolean;
var
  ExitCode: Integer;
  PowerShellExe: String;
begin
  DeleteFile(ResultPath);
  PowerShellExe := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  Result := Exec(
    PowerShellExe,
    PowerShellParameters(ScriptPath, Mode, ResultPath, AppPath, PythonPath),
    '',
    SW_HIDE,
    ewWaitUntilTerminated,
    ExitCode
  ) and (ExitCode = 0) and
    (CompareText(ReadResultValue(ResultPath, 'status'), 'ok') = 0);
end;

function RunDetection: Boolean;
begin
  Result := RunHelper(HelperPath, 'Detect', DetectResultPath, '', '');
  if Result then
  begin
    PythonExe := ReadResultValue(DetectResultPath, 'python_exe');
    PythonVersionFound := ReadResultValue(DetectResultPath, 'python_version');
    Pyaaf2VersionFound := ReadResultValue(DetectResultPath, 'pyaaf2');
  end;
end;

function OnPythonDownloadProgress(
  const Url, FileName: String; const Progress, ProgressMax: Int64
): Boolean;
begin
  if ProgressMax > 0 then
    WizardForm.StatusLabel.Caption := Format(
      'Загрузка Python: %d%%', [Progress * 100 div ProgressMax]
    )
  else
    WizardForm.StatusLabel.Caption := 'Загрузка Python...';
  Result := True;
end;

function InstallRecommendedPython: Boolean;
var
  InstallerPath: String;
  ExitCode: Integer;
begin
  Result := False;
  try
    WizardForm.StatusLabel.Caption := 'Загрузка официального Python {#PythonVersion}...';
    DownloadTemporaryFile(
      '{#PythonUrl}',
      '{#PythonInstaller}',
      '{#PythonSha256}',
      @OnPythonDownloadProgress
    );
    InstallerPath := ExpandConstant('{tmp}\{#PythonInstaller}');
    WizardForm.StatusLabel.Caption := 'Установка Python {#PythonVersion}...';
    if not Exec(
      InstallerPath,
      '/passive InstallAllUsers=0 PrependPath=0 Include_launcher=1 ' +
        'InstallLauncherAllUsers=0 Include_test=0 Include_doc=0 Include_tcltk=0',
      '',
      SW_SHOW,
      ewWaitUntilTerminated,
      ExitCode
    ) then
      exit;
    Result := ExitCode = 0;
  except
    Log('Python download/install failed: ' + GetExceptionMessage);
    Result := False;
  end;
end;

procedure OpenPythonInstructions;
var
  ErrorCode: Integer;
begin
  ShellExec(
    'open',
    'https://www.python.org/downloads/release/python-3119/',
    '',
    '',
    SW_SHOWNORMAL,
    ewNoWait,
    ErrorCode
  );
end;

procedure OpenReaperInstructions;
var
  ErrorCode: Integer;
begin
  ShellExec(
    'open',
    'https://www.reaper.fm/download.php',
    '',
    '',
    SW_SHOWNORMAL,
    ewNoWait,
    ErrorCode
  );
end;

procedure OpenPyaaf2Instructions;
var
  ErrorCode: Integer;
begin
  ShellExec(
    'open',
    'https://pypi.org/project/pyaaf2/1.7.1/',
    '',
    '',
    SW_SHOWNORMAL,
    ewNoWait,
    ErrorCode
  );
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Choice: Integer;
  Summary: String;
begin
  Result := '';
  NeedsRestart := False;
  if Prepared then
    exit;

  if not RunDetection then
  begin
    Result := 'Не удалось выполнить диагностику. Журнал: ' + SetupLogPath;
    exit;
  end;

  if ReadResultValue(DetectResultPath, 'reaper_resource_exists') <> '1' then
  begin
    if MsgBox(
      'Не найдена обычная установка REAPER.'#13#10#13#10 +
      'Сначала установите и хотя бы один раз запустите REAPER. Открыть официальный сайт?',
      mbError,
      MB_YESNO or MB_DEFBUTTON1
    ) = IDYES then
      OpenReaperInstructions;
    Result := 'После установки и первого запуска REAPER нажмите «Установить» ещё раз.';
    exit;
  end;

  if ReadResultValue(DetectResultPath, 'reaper_running') = '1' then
  begin
    Result := 'Закройте REAPER, затем нажмите «Установить» ещё раз. Это нужно для безопасной регистрации команды.';
    exit;
  end;

  if PythonExe = '' then
  begin
    Choice := MsgBox(
      'Совместимый Python не найден.'#13#10#13#10 +
      'AAF to RPP поддерживает Python 3.8-3.12. Установщик может скачать с python.org '#13#10 +
      'и запустить официальную 64-битную версию Python {#PythonVersion} (около 25 МБ).'#13#10#13#10 +
      'Python будет установлен только для текущего пользователя. Продолжить?',
      mbConfirmation,
      MB_YESNOCANCEL or MB_DEFBUTTON1
    );
    if Choice = IDCANCEL then
    begin
      Result := 'Установка Python отменена пользователем.';
      exit;
    end;
    if Choice = IDNO then
    begin
      OpenPythonInstructions;
      RuntimeConsent := False;
      Prepared := True;
      MsgBox(
        'Файлы конвертора будут установлены, но команда не заработает, пока не появится '#13#10 +
        'Python 3.8-3.12 с pyaaf2 1.7.1. После ручной установки запустите этот установщик повторно.',
        mbInformation,
        MB_OK
      );
      exit;
    end;

    if not InstallRecommendedPython then
    begin
      OpenPythonInstructions;
      Result := 'Python установить не удалось. Можно установить Python 3.11 вручную и повторить проверку. Журнал: ' + SetupLogPath;
      exit;
    end;
    if not RunDetection or (PythonExe = '') then
    begin
      Result := 'Python установился, но повторная проверка его не обнаружила. Журнал: ' + SetupLogPath;
      exit;
    end;
  end;

  Summary :=
    'Диагностика завершена:'#13#10#13#10 +
    'REAPER: найден'#13#10 +
    'Python: ' + PythonVersionFound + #13#10;
  if Pyaaf2VersionFound <> '' then
    Summary := Summary + 'pyaaf2 в системном Python: ' + Pyaaf2VersionFound + #13#10
  else
    Summary := Summary + 'pyaaf2 в системном Python: не найден'#13#10;
  Summary := Summary + #13#10 +
    'Установщик создаст отдельное окружение внутри AAF to RPP и скачает туда '#13#10 +
    'только pyaaf2 1.7.1. Другие Python-проекты изменены не будут.'#13#10#13#10 +
    'Разрешить настройку окружения?';

  RuntimeConsent := MsgBox(
    Summary,
    mbConfirmation,
    MB_YESNO or MB_DEFBUTTON1
  ) = IDYES;
  if not RuntimeConsent and (Pyaaf2VersionFound <> '1.7.1') then
  begin
    OpenPyaaf2Instructions;
    MsgBox(
      'Автоматическая настройка пропущена.'#13#10#13#10 +
      'Для ручной установки выполните:'#13#10 +
      AddQuotes(PythonExe) + ' -m pip install --user pyaaf2==1.7.1'#13#10#13#10 +
      'После этого действие сможет использовать системный Python.',
      mbInformation,
      MB_OK
    );
  end;
  Prepared := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  AppPath: String;
  RegisterSucceeded: Boolean;
  ConfigureError: String;
  ErrorText: String;
begin
  if CurStep <> ssPostInstall then
    exit;

  AppPath := ExpandConstant('{app}');
  ConfigurationSucceeded := False;
  if RuntimeConsent and (PythonExe <> '') then
  begin
    WizardForm.StatusLabel.Caption := 'Настройка отдельного Python-окружения...';
    ConfigurationSucceeded := RunHelper(
      ExpandConstant('{app}\installer\setup_environment.ps1'),
      'Configure',
      OperationResultPath,
      AppPath,
      PythonExe
    );
    if not ConfigurationSucceeded then
      ConfigureError := ReadResultValue(OperationResultPath, 'error');
  end;

  WizardForm.StatusLabel.Caption := 'Регистрация команды в REAPER...';
  RegisterSucceeded := RunHelper(
    ExpandConstant('{app}\installer\setup_environment.ps1'),
    'Register',
    OperationResultPath,
    AppPath,
    ''
  );

  if not RegisterSucceeded then
  begin
    ErrorText := ReadResultValue(OperationResultPath, 'error');
    MsgBox(
      'Файлы установлены, но команду REAPER зарегистрировать не удалось.'#13#10#13#10 +
      ErrorText + #13#10#13#10 + 'Журнал: ' + SetupLogPath,
      mbError,
      MB_OK
    );
  end
  else if RuntimeConsent and not ConfigurationSucceeded then
  begin
    MsgBox(
      'Команда REAPER зарегистрирована, но Python-окружение настроить не удалось.'#13#10#13#10 +
      ConfigureError + #13#10#13#10 + 'Повторите установку или проверьте журнал: ' + SetupLogPath,
      mbError,
      MB_OK
    );
  end
  else if ConfigurationSucceeded then
  begin
    MsgBox(
      'AAF to RPP установлен и добавлен в список действий REAPER.'#13#10#13#10 +
      'Откройте REAPER и найдите действие «AAF to RPP - Convert AAF to standalone project».',
      mbInformation,
      MB_OK
    );
  end
  else
  begin
    MsgBox(
      'Команда добавлена в REAPER, но Python-окружение не настроено.'#13#10 +
      'После ручной установки Python и pyaaf2 запустите установщик повторно.',
      mbInformation,
      MB_OK
    );
  end;
end;

procedure InitializeWizard;
begin
  ReaperResource := ExpandConstant('{userappdata}\REAPER');
  DetectResultPath := ExpandConstant('{tmp}\aaf_to_rpp_detect.txt');
  OperationResultPath := ExpandConstant('{tmp}\aaf_to_rpp_operation.txt');
  SetupLogPath := ExpandConstant('{localappdata}\AAF to RPP\setup.log');
  ExtractTemporaryFile('setup_environment.ps1');
  HelperPath := ExpandConstant('{tmp}\setup_environment.ps1');
  Prepared := False;
  RuntimeConsent := False;
  ConfigurationSucceeded := False;
end;

function InitializeUninstall: Boolean;
begin
  ReaperResource := ExpandConstant('{userappdata}\REAPER');
  DetectResultPath := ExpandConstant('{tmp}\aaf_to_rpp_uninstall_detect.txt');
  OperationResultPath := ExpandConstant('{tmp}\aaf_to_rpp_uninstall_operation.txt');
  SetupLogPath := ExpandConstant('{localappdata}\AAF to RPP\setup.log');
  HelperPath := ExpandConstant('{app}\installer\setup_environment.ps1');
  Result := True;

  if FileExists(HelperPath) and RunDetection and
    (ReadResultValue(DetectResultPath, 'reaper_running') = '1') then
  begin
    MsgBox(
      'Закройте REAPER перед удалением AAF to RPP, чтобы список действий был обновлён безопасно.',
      mbError,
      MB_OK
    );
    Result := False;
  end;
end;
