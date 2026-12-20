#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding(DefaultParameterSetName = 'Media')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Media')][string]$PackageZip,
    [Parameter(Mandatory, ParameterSetName = 'Staged')][switch]$UseStaged,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$ExpectedSha256,
    [string]$SettingsPath = (Join-Path $env:ProgramData 'PlateLog\config\installation.json'),
    [string]$ValidatorPath,
    [switch]$VerifyOnly
)

$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
if ($PSVersionTable.PSEdition -ne 'Desktop') { throw 'Run this update in elevated Windows PowerShell 5.1.' }

function Get-LocalUpdatePath([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:\\[^\\]' -or $Path.Contains('"')) { throw 'Use a dedicated absolute local path.' }
    $path = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($path))
    if (!$drive.IsReady -or $drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') {
        throw 'Offline updates require fixed local NTFS storage.'
    }
    for ($entry = $path; $entry; $entry = [IO.Path]::GetDirectoryName($entry)) {
        if ((Test-Path -LiteralPath $entry) -and ((Get-Item -LiteralPath $entry -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Update paths cannot contain links or junctions.'
        }
    }
    $path
}

function Get-SnapshotSize([string]$Root) {
    $folders = [Collections.Generic.Stack[string]]::new()
    $folders.Push($Root)
    [long]$bytes = 0
    while ($folders.Count) {
        foreach ($entry in Get-ChildItem -LiteralPath ($folders.Pop()) -Force) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Rollback storage cannot include links or junctions.' }
            if ($entry.PSIsContainer) { $folders.Push($entry.FullName) }
            else { $bytes += $entry.Length }
        }
    }
    $bytes
}

function New-PrivateUpdateDirectory([string]$Path) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
    foreach ($sid in @($owner,[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'),
            [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
        $acl.AddAccessRule($rule)
    }
    # Create the directory atomically with a private DACL, before placing media in it.
    $null = [IO.Directory]::CreateDirectory($Path,$acl)
}

function Copy-ColdTree([string]$From, [string]$To, [string]$ExcludedName) {
    $copyArguments = @($From,$To,'/E','/COPY:DATS','/DCOPY:DAT','/XJ','/SL','/R:0','/W:0','/NP','/NFL','/NDL','/NJH','/NJS')
    if ($ExcludedName) { $copyArguments += @('/XF',$ExcludedName) }
    & "$env:SystemRoot\System32\robocopy.exe" @copyArguments | Out-Host
    if ($LASTEXITCODE -gt 1) { throw 'The cold rollback copy did not complete cleanly.' }
    Set-Acl -LiteralPath $To -AclObject (Get-Acl -LiteralPath $From)
}

function Write-UpdateJson([string]$Path, $Value) {
    $temporary = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($temporary, ($Value | ConvertTo-Json -Depth 12), [Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($temporary,$Path,[NullString]::Value) }
        else { [IO.File]::Move($temporary,$Path) }
    } finally {
        if (Test-Path -LiteralPath $temporary -PathType Leaf) { [IO.File]::Delete($temporary) }
    }
}

function Write-UpdateStatus([string]$State, [string]$Message) {
    $entry = [ordered]@{ state=$State; from_commit=$fromCommit; to_commit=$toCommit
        at_utc=[DateTimeOffset]::UtcNow.ToString('o'); message=$Message }
    if ($State -in 'succeeded','rolled_back','failed','attention') {
        $script:history = @(@($entry) + @($history) | Select-Object -First 10)
    }
    $document = [ordered]@{ schema_version=1; history=$history }
    foreach ($name in $entry.Keys) { $document[$name] = $entry[$name] }
    Write-UpdateJson $statusPath $document
    Write-Host $Message
}

function Write-UpdateJournal([string]$Phase) {
    $record = [ordered]@{ schema_version=1; id=$id; phase=$Phase; at_utc=[DateTimeOffset]::UtcNow.ToString('o')
        from_commit=$fromCommit; to_commit=$toCommit; package=$package; data=$data; configuration=$config
        workspace=$workspace; retained_package=$retainedPackage; retained_data=$retainedData; saved_configuration=$savedConfig
        trial_task=$trialTaskName; originally_running=$originalRunning }
    Write-UpdateJson $journalPath $record
}

function Test-UpdateHealth([string]$Python, [string]$Address, [bool]$Hold) {
    $code = @'
import http.client, json, socket, ssl, sys, time

address, host, port, trust, pin, hold = sys.argv[1:]
context = ssl.create_default_context(cafile=None if trust == "-" else trust)
# Use the system/installation trust and independently verify the leaf belongs to this installation.
import hashlib
deadline = time.monotonic() + 45
while time.monotonic() < deadline:
    try:
        with socket.create_connection((address, int(port)), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname=host) as channel:
                if hashlib.sha256(channel.getpeercert(binary_form=True)).hexdigest() != pin:
                    raise ValueError("Unexpected HTTPS certificate")
                channel.sendall(f"GET /healthz HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii"))
                with http.client.HTTPResponse(channel) as response:
                    response.begin()
                    data = json.loads(response.read(16384))
                    if (response.status == 200 and data.get("status") == "ready" and data.get("mode") == "production"
                            and data.get("recovery_hold") is (hold == "yes")):
                        sys.exit(0)
    except (OSError, ValueError, http.client.HTTPException):
        pass
    time.sleep(1)
raise SystemExit("PlateLog did not pass the local trusted HTTPS check.")
'@
    $ca = if ($cert.TrustBundlePath) { $cert.TrustBundlePath } else { '-' }
    $mode = if ($Hold) { 'yes' } else { 'no' }
    $code | & $Python -I -B - $Address $settings.SiteName $settings.StaffPort $ca $certificatePin $mode
    if ($LASTEXITCODE -ne 0) { throw 'The updated application did not pass the trusted HTTPS check.' }
}

function Assert-IdleDatabase([string]$Python) {
    $code = @'
import json, sqlite3, sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
def local(path):
    return Path(path).resolve().is_relative_to(root)

with sqlite3.connect((root / "platelog.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=3) as db:
    settings = dict(db.execute("SELECT name, value FROM settings WHERE name IN ("
        "'archive_status', 'backup_status', 'daily_csv_status', 'registered_refresh_status', 'archive_schedule')"))
    for name in ("archive_status", "backup_status", "daily_csv_status", "registered_refresh_status"):
        if json.loads(settings.get(name, "{}")).get("result") in {"running", "queued", "waiting_for_archive", "verifying"}:
            raise SystemExit("Wait for the current PlateLog maintenance job to finish before updating.")
    folder = json.loads(settings.get("archive_schedule", "{}")).get("folder")
    if folder and not local(folder):
        raise SystemExit("The automatic updater requires archives inside the PlateLog data folder.")
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "archive_pending" in tables and db.execute("SELECT 1 FROM archive_pending LIMIT 1").fetchone():
        raise SystemExit("Finish the pending archive move before updating.")
    if "archive_files" in tables and any(not local(path) for (path,) in db.execute("SELECT path FROM archive_files")):
        raise SystemExit("The automatic updater requires all catalogued archives inside the PlateLog data folder.")
'@
    $code | & $Python -I -B - $data
    if ($LASTEXITCODE -ne 0) { throw 'The archive layout or a maintenance job blocks the offline update. See the Windows console.' }
}

function Wait-PlateLogPorts([bool]$IncludeCamera) {
    $ports = @([int]$settings.StaffPort)
    if ($IncludeCamera) { $ports += [int]$settings.CameraPort }
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    do {
        $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object {
            $_.CommandLine -and $_.CommandLine.IndexOf($package+'\.venv\Scripts\python.exe',[StringComparison]::OrdinalIgnoreCase) -ge 0 -and
                $_.CommandLine -match '(?i)(?:^|\s)-m\s+platelog\s+run(?:\s|$)'
        })
        if (!$processes.Count -and !(Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue)) { return }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'PlateLog did not release its process and listener after the startup task was stopped.'
}

$SettingsPath = Get-LocalUpdatePath $SettingsPath
$settings = Get-Content -LiteralPath $SettingsPath -Raw | ConvertFrom-Json
$package = Get-LocalUpdatePath $settings.PackageDirectory
$config = Get-LocalUpdatePath $settings.ConfigurationDirectory
$data = Get-LocalUpdatePath $settings.DataDirectory
$programPrefix = (Get-LocalUpdatePath $env:ProgramFiles) + '\'
if ($settings.SchemaVersion -ne 1 -or $settings.RuntimeSid -cne 'S-1-5-19' -or
    !$package.StartsWith($programPrefix,[StringComparison]::OrdinalIgnoreCase) -or
    $SettingsPath -ine (Join-Path $config 'installation.json') -or
    $settings.RecoveryProfilePath -ine (Join-Path $config 'recovery.json') -or $settings.RecoveryHold -eq $true) {
    throw 'Automatic updates require the standard Program Files installation, Local Service and an active recovery registration.'
}
foreach ($first in @($package,$config,$data)) {
    if (@($package,$config,$data | Where-Object { $_ -eq $first -or $_.StartsWith($first+'\',[StringComparison]::OrdinalIgnoreCase) }).Count -ne 1) {
        throw 'The application, configuration and data folders must be separate.'
    }
}
if ($settings.SiteName -notmatch '^[a-z0-9][a-z0-9.-]{0,252}$' -or $settings.ListenAddress -notmatch '^([0-9]{1,3}\.){3}[0-9]{1,3}$' -or
    $settings.CameraTransport -notin 'off','https' -or $settings.StaffPort -lt 1 -or $settings.StaffPort -gt 65535 -or
    $settings.CameraPort -lt 1 -or $settings.CameraPort -gt 65535 -or
    $settings.StaffPort -eq $settings.CameraPort) { throw 'The existing launch settings are unsupported.' }
if ($UseStaged) { $PackageZip = Join-Path $data 'update-staging\PlateLog-Windows-Offline.zip' }
$PackageZip = Get-LocalUpdatePath $PackageZip
if (!(Test-Path -LiteralPath $PackageZip -PathType Leaf) -or (Get-Item -LiteralPath $PackageZip).Length -gt 128MB) {
    throw 'Choose an offline ZIP within the 128 MiB package limit.'
}
if (!$ValidatorPath) { $ValidatorPath = Join-Path $PSScriptRoot 'app\platelog\updates.py' }
$ValidatorPath = Get-LocalUpdatePath $ValidatorPath
if ($ValidatorPath.StartsWith($data+'\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Use the independently approved validator from the reviewed update tools.' }

$currentPython = Get-LocalUpdatePath (Join-Path $package '.venv\Scripts\python.exe')
$baseExecutable = & $currentPython -I -S -B -c 'import sys; print(sys._base_executable)'
if ($LASTEXITCODE -ne 0) { throw 'The installed Python runtime could not be verified.' }
$basePython = Get-LocalUpdatePath $baseExecutable
& $currentPython -I -B (Join-Path $package 'setup\bootstrap_admin.py') --check-runtime --timezone $settings.Timezone --data-dir $data | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'The existing Windows runtime is unsupported.' }
$powershell = Join-Path $PSHOME 'powershell.exe'
$launcher = Join-Path $package 'Start-PlateLog.ps1'
$normalArguments = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -SettingsPath "{1}"' -f $launcher,$SettingsPath
$task = Get-ScheduledTask -TaskName 'PlateLog' -TaskPath '\'
if ($task.State -notin 'Ready','Running' -or $task.Description -cne ('PlateLog Windows Server startup; settings='+$SettingsPath) -or
    $task.Principal.UserId -notin 'S-1-5-19','NT AUTHORITY\LOCAL SERVICE','LOCAL SERVICE' -or @($task.Actions).Count -ne 1 -or
    $task.Principal.LogonType -ne 'ServiceAccount' -or $task.Principal.RunLevel -ne 'Limited' -or
    $task.Actions[0].Execute -ine $powershell -or $task.Actions[0].WorkingDirectory -ine $package -or
    $task.Actions[0].Arguments -cnotin @($normalArguments, ($normalArguments+' -EnableCamera')) -or
    (Get-Service -Name 'PlateLog' -ErrorAction SilentlyContinue)) { throw 'The expected standard PlateLog startup task could not be verified.' }
$originalRunning = $task.State -eq 'Running'
$cameraTransport = if ($task.Actions[0].Arguments.EndsWith(' -EnableCamera')) { 'https' } else { [string]$settings.CameraTransport }
$cert = Get-Content -LiteralPath (Get-LocalUpdatePath (Join-Path $config 'certificate.json')) -Raw | ConvertFrom-Json
$certificateCode = @'
import hashlib, pathlib, re, ssl, sys

cert = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                 pathlib.Path(sys.argv[1]).read_text(encoding="ascii"), re.S)
print(hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.group())).hexdigest())
'@
$certificatePin = $certificateCode | & $basePython -I -S -B - (Get-LocalUpdatePath $cert.CertificatePath)
if ($LASTEXITCODE -ne 0 -or $certificatePin -cnotmatch '^[a-f0-9]{64}$') { throw 'The installed HTTPS certificate could not be verified.' }
$profile = Get-Content -LiteralPath (Get-LocalUpdatePath $settings.RecoveryProfilePath) -Raw | ConvertFrom-Json
$installerAsset = @($profile.assets | Where-Object role -CEQ 'python_installer')
if ($installerAsset.Count -ne 1) { throw 'The approved Python installer must be registered before updating.' }
$installerPath = Get-LocalUpdatePath $installerAsset[0].path
if ($installerPath.StartsWith($package+'\',[StringComparison]::OrdinalIgnoreCase) -or
    (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash -ine $installerAsset[0].sha256) {
    throw 'The approved Python installer is unavailable outside the application folder.'
}

$statusPath = Get-LocalUpdatePath (Join-Path $config 'update-status.json')
# A pending state is preserved across interruption. The existing task is left disabled until IT recovers it.
$lockPath = Get-LocalUpdatePath (Join-Path $config 'update.lock')
$lock = [IO.File]::Open($lockPath,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
$id = [guid]::NewGuid().ToString('N')
$workspace = Join-Path (Split-Path -Parent $package) ('.update-' + $id)
$unpacked = Join-Path $workspace 'candidate'
$retainedPackage = Join-Path $workspace 'previous-package'
$savedConfig = Join-Path $workspace 'previous-config'
$retainedZip = Join-Path $workspace 'PlateLog-Windows-Offline.zip'
$rollbackRoot = Join-Path (Split-Path -Parent $data) ('.platelog-rollback-' + $id)
$retainedData = Join-Path $rollbackRoot 'previous-data'
$trialSettingsPath = Join-Path $config ('update-trial-' + $id + '.json')
$trialTaskName = 'PlateLog update trial ' + $id
$journalDirectory = Get-LocalUpdatePath (Join-Path $config 'update-recovery')
$journalPath = Join-Path $journalDirectory ($id + '.json')
$history = @(); $fromCommit = ''; $toCommit = ''
$statusStarted = $false; $normalDisabled = $false; $configChanged = $false; $trialRegistered = $false; $normalActivationAttempted = $false
$previousDirectory = [Environment]::CurrentDirectory
$locationSet = $false; $workspaceCreated = $false; $transcriptStarted = $false
try {
    if (Test-Path -LiteralPath $statusPath -PathType Leaf) {
        if ((Get-Item -LiteralPath $statusPath).Length -gt 65536) { throw 'The previous update status requires local review.' }
        $previous = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($previous.state -in 'preparing','applying','attention') { throw 'Finish or recover the previous change before starting another update.' }
        $history = @($previous.history | Where-Object { $_ } | Select-Object -First 10)
    }
    New-PrivateUpdateDirectory $workspace
    $workspaceCreated = $true
    [IO.File]::Copy($PackageZip,$retainedZip,$false)
    if ((Get-FileHash -LiteralPath $retainedZip -Algorithm SHA256).Hash -ine $ExpectedSha256) {
        throw 'The ZIP does not match the independently approved SHA-256.'
    }
    $validatorArguments = @('-I','-B',$ValidatorPath,'--current-package',$package,'--zip',$retainedZip,'--sha256',$ExpectedSha256)
    $preview = (& $basePython @validatorArguments | Out-String | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or !$preview) { throw 'The update package could not be verified.' }
    if ($VerifyOnly -or $preview.status -ne 'ready') {
        $preview
        if ($preview.status -ne 'ready') { throw $preview.message }
        return
    }
    $fromCommit = $preview.current_commit; $toCommit = $preview.target_commit
    $verified = (& $basePython @validatorArguments --extract-to $unpacked | Out-String | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or $verified.status -ne 'ready' -or $verified.target_commit -cne $toCommit) {
        throw 'The verified update could not be extracted.'
    }
    $nextRevision = Get-Content -LiteralPath (Join-Path $unpacked 'SOURCE-REVISION.json') -Raw | ConvertFrom-Json
    $oldRevision = Get-Content -LiteralPath (Join-Path $package 'SOURCE-REVISION.json') -Raw | ConvertFrom-Json
    foreach ($field in 'python_reference','sqlite_reference','openssl_reference') {
        if (!$nextRevision.$field -or $nextRevision.$field -cne $oldRevision.$field) { throw 'A runtime change needs a separate validated upgrade procedure.' }
    }
    Push-Location -LiteralPath $workspace
    $locationSet = $true
    [Environment]::CurrentDirectory = $workspace
    Assert-IdleDatabase $basePython
    if (!(Test-Path -LiteralPath $journalDirectory -PathType Container)) { New-PrivateUpdateDirectory $journalDirectory }
    if (!(Get-Acl -LiteralPath $journalDirectory).AreAccessRulesProtected) { throw 'The update recovery journal directory must have private permissions.' }
    $null = Start-Transcript -LiteralPath (Join-Path $workspace 'Update.log')
    $transcriptStarted = $true
    Write-UpdateJournal 'preparing'
    $statusStarted = $true
    Write-UpdateStatus 'preparing' 'Preparing the offline update and cold rollback storage.'
    [long]$systemReserve = (Get-SnapshotSize $config) + 1GB
    $dataDrive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($data))
    $systemDrive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($package))
    if ($systemDrive.AvailableFreeSpace -lt $systemReserve) { throw 'There is too little system disk space for the candidate and configuration rollback.' }
    New-PrivateUpdateDirectory $rollbackRoot
    $normalDisabled = $true
    Disable-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' | Out-Null
    if ($originalRunning) { Stop-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' }
    Wait-PlateLogPorts ($cameraTransport -eq 'https')

    Assert-IdleDatabase $basePython
    $dataBytes = Get-SnapshotSize $data
    if ($dataDrive.Name -eq $systemDrive.Name) { $dataBytes += $systemReserve }
    if ($dataDrive.AvailableFreeSpace -lt ($dataBytes + 1GB)) { throw 'There is too little data disk space for a complete cold rollback copy.' }
    Write-UpdateStatus 'applying' 'PlateLog is offline while Windows prepares the candidate and the rollback copy.'
    Copy-ColdTree $config $savedConfig 'update.lock'
    Write-UpdateJournal 'replacing-data'
    [IO.Directory]::Move($data,$retainedData)
    Copy-ColdTree $retainedData $data
    Write-UpdateJournal 'replacing-package'
    [IO.Directory]::Move($package,$retainedPackage)
    [IO.Directory]::Move($unpacked,$package)
    # The reviewed helper is loaded only after the independently verified ZIP is installed.
    . (Join-Path $package 'setup\CertificateSetup.ps1')
    $runtimeSid = Get-PlateLogRuntimeSid 'S-1-5-19'
    $null = New-Item -ItemType Directory -Path (Join-Path $package 'recovery-media')
    $newZip = Join-Path $package 'recovery-media\PlateLog-Windows-Offline.zip'
    [IO.File]::Move($retainedZip,$newZip)
    Set-PlateLogRestrictedAcl $package $runtimeSid
    Set-PlateLogRestrictedAcl $newZip $runtimeSid
    & $basePython -I -B -m venv (Join-Path $package '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'The offline environment could not be created.' }
    $candidatePython = Join-Path $package '.venv\Scripts\python.exe'
    & $candidatePython -I -m pip --isolated --disable-pip-version-check --no-input install --no-index --no-cache-dir --only-binary=:all: `
        --require-hashes --no-compile --find-links (Join-Path $package 'wheels') -r (Join-Path $package 'requirements.offline.txt') | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The candidate offline dependencies could not be installed.' }
    & $candidatePython -I -m pip --isolated --disable-pip-version-check check | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The candidate offline dependencies did not pass validation.' }

    $trial = [ordered]@{}
    foreach ($property in $settings.PSObject.Properties) { $trial[$property.Name] = $property.Value }
    $trial.ListenAddress = '127.0.0.1'; $trial.CameraTransport = 'off'; $trial.RecoveryHold = $true
    $trial.Remove('RecoveryProfilePath')
    Write-UpdateJson $trialSettingsPath $trial
    Set-PlateLogRestrictedAcl $trialSettingsPath $runtimeSid
    $verify = @(& $launcher -SettingsPath $trialSettingsPath -VerifyOnly)
    if (@($verify | Where-Object Result -EQ 'Verified').Count -ne 1) { throw 'The candidate production launcher did not pass its preflight.' }

    $trialArgs = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -SettingsPath "{1}"' -f $launcher,$trialSettingsPath
    $trialAction = New-ScheduledTaskAction -Execute $powershell -Argument $trialArgs -WorkingDirectory $package
    $trialPrincipal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
    $trialOptions = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 6)
    Write-UpdateJournal 'isolated-trial'
    Register-ScheduledTask -TaskName $trialTaskName -TaskPath '\' -Action $trialAction -Principal $trialPrincipal -Settings $trialOptions | Out-Null
    $trialRegistered = $true
    Start-ScheduledTask -TaskName $trialTaskName -TaskPath '\'
    Test-UpdateHealth $candidatePython '127.0.0.1' $true
    Stop-ScheduledTask -TaskName $trialTaskName -TaskPath '\'
    Wait-PlateLogPorts $false
    Unregister-ScheduledTask -TaskName $trialTaskName -TaskPath '\' -Confirm:$false
    $trialRegistered = $false

    $register = @('-E','-s','-B','-m','platelog','recovery-register','--settings',$SettingsPath,'--package-zip',$newZip,
        '--python-installer',$installerPath,'--timezone',$settings.Timezone,'--camera-transport',$cameraTransport,'--replace')
        foreach ($aliasName in @($settings.StaffAliases)) {
            if ($aliasName) { $register += @('--staff-alias',$aliasName) }
        }
    if ($profile.PSObject.Properties['backup_storage']) {
        $register += @('--backup-storage-root',$profile.backup_storage.root,'--backup-storage-sid',$profile.backup_storage.sid)
    }
    Write-UpdateJournal 'registering-recovery'
    $configChanged = $true
    Push-Location -LiteralPath (Join-Path $package 'app')
    try {
        & $candidatePython @register | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'The new recovery media registration failed validation.' }
    } finally { Pop-Location }
    Set-PlateLogRestrictedAcl $settings.RecoveryProfilePath $runtimeSid
    [IO.File]::Delete($trialSettingsPath)

    # From here, a normal start can accept new writes. Preserve it on an ambiguous failure.
    Write-UpdateJournal 'activating'
    $normalActivationAttempted = $true
    Enable-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' | Out-Null
    $normalDisabled = $false
    if ($originalRunning) {
        Start-ScheduledTask -TaskName 'PlateLog' -TaskPath '\'
        $address = if ($settings.ListenAddress -eq '0.0.0.0') { '127.0.0.1' } else { $settings.ListenAddress }
        Test-UpdateHealth $candidatePython $address $false
    }
    Write-UpdateJournal 'succeeded'
    Write-UpdateStatus 'succeeded' 'The offline update passed verification. The previous release and cold rollback copy are retained.'
    Write-Host ('Rollback locations on this server: ' + $workspace + ' and ' + $rollbackRoot)
} catch {
    $failure = $_
    if (!$statusStarted) { throw }
    if ($normalActivationAttempted) {
        Write-UpdateJournal 'attention'
        Write-UpdateStatus 'attention' 'The candidate passed in isolation, but activation needs local review. Current data and rollback copies are retained.'
        throw $failure
    }
    try {
        try { Write-UpdateJournal 'restoring-previous' } catch { Write-Warning 'The private journal could not be updated before rollback.' }
        if ($trialRegistered) {
            Stop-ScheduledTask -TaskName $trialTaskName -TaskPath '\'
            Wait-PlateLogPorts $false
            Unregister-ScheduledTask -TaskName $trialTaskName -TaskPath '\' -Confirm:$false
        }
        if (Test-Path -LiteralPath $trialSettingsPath -PathType Leaf) { [IO.File]::Delete($trialSettingsPath) }
        if (Test-Path -LiteralPath $retainedPackage -PathType Container) {
            if (Test-Path -LiteralPath $package) { [IO.Directory]::Move($package,(Join-Path $workspace 'failed-package')) }
            [IO.Directory]::Move($retainedPackage,$package)
        }
        if (Test-Path -LiteralPath $retainedData -PathType Container) {
            if (Test-Path -LiteralPath $data) { [IO.Directory]::Move($data,(Join-Path $rollbackRoot 'failed-data')) }
            [IO.Directory]::Move($retainedData,$data)
        }
        if ($configChanged) {
            $previousRecovery = Join-Path $savedConfig 'recovery.json'
            $recoveryAcl = Get-Acl -LiteralPath $previousRecovery
            $replacement = Join-Path $config ('recovery-' + $id + '.tmp')
            [IO.File]::Copy($previousRecovery,$replacement,$false)
            [IO.File]::Replace($replacement,$settings.RecoveryProfilePath,[NullString]::Value)
            Set-Acl -LiteralPath $settings.RecoveryProfilePath -AclObject $recoveryAcl
        }
        if ($normalDisabled) {
            Enable-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' | Out-Null
            if ($originalRunning) {
                Start-ScheduledTask -TaskName 'PlateLog' -TaskPath '\'
                $address = if ($settings.ListenAddress -eq '0.0.0.0') { '127.0.0.1' } else { $settings.ListenAddress }
                Test-UpdateHealth $currentPython $address $false
            }
        }
        Write-UpdateJournal 'rolled-back'
        Write-UpdateStatus 'rolled_back' 'The update failed before activation. The previous application and data were restored.'
    } catch {
        Write-UpdateJournal 'attention'
        Write-UpdateStatus 'attention' 'The update stopped before rollback could be confirmed. Review the retained rollback files from Windows.'
        throw
    }
    throw $failure
} finally {
    if ($transcriptStarted) { $null = Stop-Transcript -ErrorAction SilentlyContinue }
    if ($locationSet) {
        if ([IO.Directory]::Exists($previousDirectory)) { [Environment]::CurrentDirectory = $previousDirectory }
        Pop-Location -ErrorAction SilentlyContinue
    }
    if ($workspaceCreated -and !$statusStarted -and (Test-Path -LiteralPath $workspace -PathType Container)) {
        try {
            $resolvedWorkspace = Get-LocalUpdatePath $workspace
            if ($resolvedWorkspace -cne (Join-Path (Split-Path -Parent $package) ('.update-' + $id))) { throw 'Unexpected update workspace.' }
            $null = Get-SnapshotSize $resolvedWorkspace
            [IO.Directory]::Delete($resolvedWorkspace,$true)
        } catch { Write-Warning 'Windows could not safely remove the private verification workspace.' }
    }
    $lock.Dispose()
}
