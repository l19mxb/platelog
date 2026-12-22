#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Status','Restart','Firewall','ResetAdmin','RenewCertificate')][string]$Operation,
    [switch]$LoadOwnershipHelpers
)

$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
. (Join-Path $PSScriptRoot 'Uninstall-PlateLog.ps1') -LoadUninstallOwnershipHelpers
. (Join-Path $PSScriptRoot 'PlateLogFirewall.ps1')

function Assert-PlateLogRepairProtected([string]$Path) {
    $path = Get-UninstallPath $Path
    $acl = Get-Acl -LiteralPath $path
    $trusted = @(
        'S-1-5-18'
        'S-1-5-32-544'
        [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    )
    $sidType = [Security.Principal.SecurityIdentifier]
    $write = [Security.AccessControl.FileSystemRights]'Write, Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
    $writers = @($acl.GetOwner($sidType).Value)
    $writers += @($acl.GetAccessRules($true,$true,$sidType) | Where-Object {
        $_.AccessControlType -eq 'Allow' -and ($_.FileSystemRights -band $write)
    } | ForEach-Object { $_.IdentityReference.Value })
    if (@($writers | Where-Object { $_ -notin $trusted }).Count) {
        # A different Windows administrator may have run the original setup.
        if (!$script:plateLogRepairCheckedAdministrators) {
            try {
                $script:plateLogRepairAdministrators = @(Microsoft.PowerShell.LocalAccounts\Get-LocalGroupMember -SID 'S-1-5-32-544' |
                    ForEach-Object { $_.SID.Value })
            } catch { throw "Unable to verify all writers on $path against local Windows administrators." }
            $script:plateLogRepairCheckedAdministrators = $true
        }
        $trusted += $script:plateLogRepairAdministrators
    }
    if (@($writers | Where-Object { $_ -notin $trusted }).Count) {
        throw "PlateLog setup found unexpected write permissions on $path. Ask IT to review the installation permissions."
    }
}

function Assert-PlateLogRepairManifest([string]$Package) {
    $manifest = Get-UninstallPath (Join-Path $Package 'SHA256SUMS.txt')
    Assert-PlateLogRepairProtected $manifest
    if ((Get-Item -LiteralPath $manifest).Length -gt 1MB) { throw 'The package manifest is too large.' }
    $seen = @{}
    foreach ($line in Get-Content -LiteralPath $manifest -Encoding UTF8) {
        if ($line -notmatch '^([a-f0-9]{64})  ((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+)$') { throw 'The package manifest is invalid.' }
        $expected = $Matches[1]
        $name = $Matches[2]
        if ($seen.ContainsKey($name) -or $name.StartsWith('/') -or $name -match '(?:^|/)\.{1,2}(?:/|$)') {
            throw 'The package has an invalid or duplicate manifest path.'
        }
        $seen[$name] = $true
        $path = Get-UninstallPath (Join-Path $Package ($name.Replace('/','\')))
        if (!(Test-Within $path $Package) -or (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $expected) {
            throw "The installed package did not match its manifest: $name"
        }
    }
    foreach ($required in 'Start-PlateLog.ps1','Install-PlateLogTask.ps1','Set-PlateLogCertificate.ps1','setup/CertificateSetup.ps1',
        'setup/bootstrap_admin.py','setup/check_certificate.py','app/platelog/__main__.py','app/platelog/runtime_policy.py') {
        if (!$seen.ContainsKey($required)) { throw "The manifest is missing $required." }
    }
    foreach ($folder in 'app','setup') {
        $root = Get-UninstallPath (Join-Path $Package $folder)
        Assert-PlateLogRepairProtected $root
        Assert-PlainTree $root
        foreach ($entry in Get-ChildItem -LiteralPath $root -Force -Recurse) {
            $relative = $entry.FullName.Substring($Package.Length + 1).Replace('\','/')
            if (!$entry.PSIsContainer -and !$seen.ContainsKey($relative)) {
                throw "The installed package contains an unexpected file: $relative"
            }
            Assert-PlateLogRepairProtected $entry.FullName
        }
    }
    Assert-PlateLogRepairProtected (Join-Path $Package 'Install-PlateLogTask.ps1')
    Assert-PlateLogRepairProtected (Join-Path $Package 'Start-PlateLog.ps1')
}

function Get-PlateLogRepairState {
    $programFiles = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)
    $programData = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)
    $enrollment = Get-UninstallPath (Join-Path $programFiles 'PlateLog')
    $package = Get-UninstallPath (Join-Path $enrollment 'server')
    $config = Get-UninstallPath (Join-Path $programData 'PlateLog\config')
    $settingsPath = Join-Path $config 'installation.json'
    if (!(Test-Path -LiteralPath $settingsPath -PathType Leaf)) {
        throw 'No complete PlateLog configuration was found. Open the original setup log before retrying.'
    }
    foreach ($folder in $package,$config) {
        Assert-OwnedDirectory $folder
        Assert-PlateLogRepairProtected $folder
    }
    foreach ($record in 'installation.json','certificate-setup.json','certificate.json') {
        Assert-PlateLogRepairProtected (Join-Path $config $record)
    }
    $settings = Read-InstallRecord $settingsPath
    $marker = Read-InstallRecord (Join-Path $config 'certificate-setup.json')
    $certificate = Read-InstallRecord (Join-Path $config 'certificate.json')
    $data = Get-UninstallPath $settings.DataDirectory
    Assert-OwnedDirectory $data -Data
    $address = $null
    [int]$staff = 0
    [int]$camera = 0
    if ($settings.SchemaVersion -ne 1 -or $settings.RuntimeSid -cne 'S-1-5-19' -or
        $settings.PackageDirectory -ine $package -or $settings.ConfigurationDirectory -ine $config -or
        $marker.Owner -cne 'PlateLog certificate setup' -or $marker.SchemaVersion -ne 1 -or
        $certificate.SchemaVersion -ne 1 -or $certificate.ServerName -cne $settings.SiteName -or
        $settings.SiteName -notmatch '^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$' -or
        ![Net.IPAddress]::TryParse([string]$settings.ListenAddress,[ref]$address) -or
        $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
        ![int]::TryParse([string]$settings.StaffPort,[ref]$staff) -or $staff -lt 1 -or $staff -gt 65535 -or
        ![int]::TryParse([string]$settings.CameraPort,[ref]$camera) -or $camera -lt 1 -or $camera -gt 65535 -or
        $settings.CameraTransport -notin 'off','https' -or ($settings.CameraTransport -eq 'https' -and $staff -eq $camera) -or
        (Test-Within $data $enrollment) -or (Test-Within $enrollment $data) -or
        (Test-Within $data $config) -or (Test-Within $config $data) -or
        (Test-Within $data $env:SystemRoot) -or (Test-Within $env:SystemRoot $data)) {
        throw 'The installation settings do not match this Windows Setup installation.'
    }
    $python = Get-UninstallPath (Join-Path $package '.venv\Scripts\python.exe')
    foreach ($path in (Split-Path -Parent (Split-Path -Parent $python)),(Split-Path -Parent $python),
        (Join-Path $package '.venv\pyvenv.cfg'),$python) {
        Assert-PlateLogRepairProtected $path
    }
    $task = Get-OwnedStartupTask $package $settingsPath
    $hold = $settings.RecoveryHold -eq $true -and (!$task -or $task.Actions[0].Arguments -notmatch ' -ResumeAfterRecovery$')
    $cameraEnabled = $settings.CameraTransport -eq 'https' -or ($task -and $task.Actions[0].Arguments -match ' -EnableCamera(?: |$)')
    [pscustomobject]@{
        Settings=$settings; SettingsPath=$settingsPath; Package=$package; Data=$data; Config=$config
        Certificate=$certificate; Task=$task; Python=$python; StaffPort=$staff; CameraPort=$camera
        CameraEnabled=$cameraEnabled; Hold=$hold; Address=$(if ($address.Equals([Net.IPAddress]::Any)) { '127.0.0.1' } else { $address.ToString() })
    }
}

function Assert-PlateLogRepairUpdateIdle([string]$Configuration) {
    $record = Join-Path $Configuration 'update-status.json'
    $null = Get-UninstallPath $record
    if (Test-Path -LiteralPath $record) {
        Assert-PlateLogRepairProtected $record
        $status = Read-InstallRecord $record
        if ($status.schema_version -ne 1 -or $status.state -notin 'succeeded','rolled_back','failed') {
            throw 'Resolve the pending PlateLog update or rollback before using repair.'
        }
    }
}

function Invoke-PlateLogRepairPython([string]$Python, [string]$Source, [string[]]$Arguments, [int]$Seconds) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $Python
    $start.Arguments = (@('-I','-S','-B','-') + $Arguments | ForEach-Object {
        if ($_ -match '["\r\n]') { throw 'A configured argument contains an unsupported character.' }
        '"' + [regex]::Replace($_,'(\\+)$','$1$1') + '"'
    }) -join ' '
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = [Diagnostics.Process]::Start($start)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        $inputCode = [Text.Encoding]::ASCII.GetBytes($Source)
        $process.StandardInput.BaseStream.Write($inputCode,0,$inputCode.Length)
        $process.StandardInput.Close()
        if (!$process.WaitForExit($Seconds * 1000)) {
            try { $process.Kill() } catch [InvalidOperationException] {}
            throw 'The local PlateLog diagnostic did not finish in time.'
        }
        if ($process.ExitCode -ne 0) { throw ("Local PlateLog check failed: " + $errors.Result.Trim()) }
        return $output.Result.Trim()
    } finally { $process.Dispose() }
}

function Assert-PlateLogRepairJobsIdle($State) {
    $database = Get-UninstallPath (Join-Path $State.Data 'platelog.sqlite3')
    foreach ($suffix in '-wal','-shm','-journal') { $null = Get-UninstallPath ($database + $suffix) }
    $code = @'
import json, sqlite3, sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True, timeout=3) as db:
    for (value,) in db.execute("SELECT value FROM settings WHERE name IN "
                               "('archive_status','backup_status','daily_csv_status','registered_refresh_status')"):
        if json.loads(value).get("result") in {"running","queued","waiting_for_archive","verifying"}:
            raise SystemExit("Wait for the current PlateLog maintenance job to finish before restarting.")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_pending'").fetchone():
        if db.execute("SELECT 1 FROM archive_pending LIMIT 1").fetchone():
            raise SystemExit("Finish the pending archive move before restarting.")
'@
    $null = Invoke-PlateLogRepairPython $State.Python $code @($database) 10
}

function Test-PlateLogRepairHealth($State, [ValidateRange(1,120)][int]$WaitSeconds = 3, [switch]$Camera) {
    $trust = if ($State.Certificate.TrustBundlePath) { Get-UninstallPath $State.Certificate.TrustBundlePath } else { '-' }
    $leaf = Get-UninstallPath $State.Certificate.CertificatePath
    $port = if ($Camera) { $State.CameraPort } else { $State.StaffPort }
    $hold = if ($State.Hold) { 'yes' } else { 'no' }
    $mode = if ($Camera) { 'camera' } else { 'staff' }
    $code = @'
import hashlib, http.client, json, re, socket, ssl, sys, time
from pathlib import Path

address, hostname, port, trust, leaf, hold, mode, wait = sys.argv[1:]
certificate = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                        Path(leaf).read_text(encoding="ascii"), re.S)
if not certificate:
    raise SystemExit("The registered HTTPS certificate could not be read.")
fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate.group())).digest()
context = ssl.create_default_context(cafile=None if trust == "-" else trust)
deadline = time.monotonic() + int(wait)
name = hostname if port == "443" else f"{hostname}:{port}"
while True:
    try:
        with socket.create_connection((address, int(port)), timeout=2) as raw:
            with context.wrap_socket(raw, server_hostname=hostname) as channel:
                if hashlib.sha256(channel.getpeercert(binary_form=True)).digest() != fingerprint:
                    raise ValueError("The listener presented a different HTTPS certificate.")
                if mode == "staff":
                    channel.sendall(f"GET /healthz HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode("ascii"))
                    with http.client.HTTPResponse(channel) as response:
                        response.begin()
                        health = json.loads(response.read(16384))
                        if (response.status != 200 or health.get("status") != "ready"
                                or health.get("mode") != "production" or health.get("recovery_hold") is not (hold == "yes")):
                            raise ValueError("The application did not report the expected readiness and recovery mode.")
                print("Trusted HTTPS verified.")
                break
    except (OSError, ValueError, http.client.HTTPException) as error:
        if time.monotonic() >= deadline:
            raise SystemExit(str(error)) from None
        time.sleep(0.5)
'@
    Invoke-PlateLogRepairPython $State.Python $code @($State.Address,$State.Settings.SiteName,
        [string]$port,$trust,$leaf,$hold,$mode,[string]$WaitSeconds) ($WaitSeconds + 10)
}

function Wait-PlateLogRepairTaskReady($State) {
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    do {
        $task = Get-OwnedStartupTask $State.Package $State.SettingsPath
        if (!$task -or $task.State -notin 'Running','Ready') { throw 'The Windows startup task is unavailable.' }
        $ports = @($State.StaffPort)
        if ($State.CameraEnabled) { $ports += $State.CameraPort }
        if ($task.State -eq 'Ready' -and !(Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue)) {
            Wait-PlateLogStopped $State.Package
            return $task
        }
        Start-Sleep -Milliseconds 350
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'The existing task did not release its listeners after stopping. Review it in Task Scheduler.'
}

function Show-PlateLogRepairStatus($State) {
    Write-Host ("Website: https://{0}:{1}/" -f $State.Settings.SiteName,$State.StaffPort)
    Write-Host "Data folder: $($State.Data)"
    if (!$State.Task) { Write-Host 'Windows startup task: missing'; return }
    $info = Get-ScheduledTaskInfo -TaskName 'PlateLog' -TaskPath '\'
    Write-Host "Windows startup task: $($State.Task.State)"
    Write-Host "Last startup: $($info.LastRunTime), result $($info.LastTaskResult)"
    if ($State.Hold) { Write-Host 'Recovery hold is active.' }
    if ($State.Task.State -eq 'Running') {
        try { Write-Host (Test-PlateLogRepairHealth $State) }
        catch { Write-Warning $_.Exception.Message }
    }
}

function Invoke-PlateLogRepairRestart($State) {
    if ($State.Hold) { throw 'Complete recovery hold using the restore guide before restarting through this wizard.' }
    if ($State.Task -and $State.Task.State -notin 'Ready','Running') {
        throw 'The Windows startup task is disabled or unavailable. Ask IT to review it.'
    }
    if ($State.Task) {
        Write-Host 'This restarts the PlateLog Windows startup task. Staff connections and camera intake will briefly pause.'
    } else {
        Write-Host 'This registers and starts the missing PlateLog startup task as Local Service using the saved installation settings.'
    }
    Write-Host 'Finish any running exports or maintenance before proceeding.'
    if ((Read-Host 'Type START PLATELOG to continue') -cne 'START PLATELOG') { Write-Host 'Cancelled.'; return }
    Assert-PlateLogRepairManifest $State.Package
    $task = Get-OwnedStartupTask $State.Package $State.SettingsPath
    if (!$task -or $task.State -eq 'Ready') {
        Wait-PlateLogStopped $State.Package
        $ports = @($State.StaffPort)
        if ($State.CameraEnabled) { $ports += $State.CameraPort }
        if (Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue) {
            throw 'A configured PlateLog port is already listening. Ask IT to check the port before starting.'
        }
    }
    if ($State.Task) {
        if (!$task -or $task.State -notin 'Ready','Running') { throw 'The Windows startup task changed before restart.' }
        if ($task.State -eq 'Running') {
            Assert-PlateLogRepairJobsIdle $State
            Stop-ScheduledTask -InputObject $task
            $task = Wait-PlateLogRepairTaskReady $State
        }
    } else {
        if ($task) { throw 'The Windows startup task appeared before registration.' }
        foreach ($file in 'recovery.json','certificate.json') {
            Assert-PlateLogRepairProtected (Join-Path $State.Config $file)
        }
        if ($State.Settings.RecoveryProfilePath -ine (Join-Path $State.Config 'recovery.json')) {
            throw 'The offline recovery configuration is incomplete. Review the last setup log.'
        }
        & (Join-Path $State.Package 'Install-PlateLogTask.ps1') -SettingsPath $State.SettingsPath -EnableCamera:$State.CameraEnabled | Out-Host
        $task = Get-OwnedStartupTask $State.Package $State.SettingsPath
        if (!$task -or $task.State -ne 'Ready') { throw 'The new Windows startup task could not be verified.' }
    }
    Start-ScheduledTask -InputObject $task
    Write-Host (Test-PlateLogRepairHealth $State -WaitSeconds 75)
}

function Invoke-PlateLogRepairFirewall($State) {
    if (!$State.Task -or $State.Task.State -ne 'Running' -or $State.Hold) {
        throw 'Firewall setup requires PlateLog running in production. Use Check status or Start or restart first.'
    }
    Write-Host '1. Staff HTTPS (443)'
    Write-Host '2. Camera HTTPS (8766)'
    $choice = Read-Host 'Choose a rule, or press Enter to cancel'
    if ($choice -notin '1','2') { Write-Host 'Cancelled.'; return }
    if ($choice -eq '1') {
        if ($State.StaffPort -ne 443) { throw 'Ask IT to configure the custom staff port.' }
        $rule = @{Name='PlateLog-Staff-HTTPS';DisplayName='PlateLog staff HTTPS';Port=443}
    } else {
        if (!$State.CameraEnabled -or $State.CameraPort -ne 8766) {
            throw 'Camera HTTPS must already be enabled on 8766. Ask IT to review the camera listener settings.'
        }
        $rule = @{Name='PlateLog-Camera-HTTPS';DisplayName='PlateLog camera HTTPS';Port=8766}
    }
    $source = Read-Host 'Approved IPv4 addresses or subnets separated by commas, or Any. Enter cancels'
    if (!$source) { Write-Host 'Cancelled.'; return }
    $rule.Addresses = @(ConvertTo-PlateLogFirewallScope $source)
    Write-Host ("Allow {0} from {1}" -f $rule.DisplayName, ($rule.Addresses -join ', '))
    if ((Read-Host 'Type ADD FIREWALL RULE to continue') -cne 'ADD FIREWALL RULE') { Write-Host 'Cancelled.'; return }
    Write-Host (Test-PlateLogRepairHealth $State)
    if ($choice -eq '2') { Write-Host (Test-PlateLogRepairHealth $State -Camera) }
    Add-PlateLogFirewallRule @rule
    Write-Host "Windows Firewall rule $($rule.Name) created. Verify access from an approved device."
}

function Invoke-PlateLogRepairCertificateRenewal($State) {
    if ($State.Certificate.Mode -cne 'PlateLogGenerated') {
        throw 'This installation uses an IT-managed certificate. Ask IT to supply the renewal.'
    }
    $renew = Join-Path $State.Package 'Set-PlateLogCertificate.ps1'
    Assert-PlateLogRepairProtected $renew
    Write-Host 'The renewed certificate needs to be trusted by staff PCs and cameras before restarting PlateLog.'
    if ((Read-Host 'Type RENEW CERTIFICATE to generate a replacement') -cne 'RENEW CERTIFICATE') { return }
    Assert-PlateLogRepairManifest $State.Package
    & $renew -SettingsPath $State.SettingsPath -CertificateMode PlateLogGenerated | Out-Host
    Write-Host 'Distribute the new public certificate, then choose Start or restart PlateLog.'
    Write-Host 'If full backups are configured, re-register the updated recovery assets using IT-COMMANDS.md.'
}

function Invoke-PlateLogRepair([string]$Action) {
    if ($Action -eq 'ResetAdmin') {
        $reset = Join-Path $PSScriptRoot 'Reset-PlateLogAdmin.ps1'
        $arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}"' -f $reset
        $worker = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $arguments -NoNewWindow -Wait -PassThru
        if ($worker.ExitCode -ne 0) { throw 'The Admin passphrase reset did not complete. Review the details above.' }
        return
    }
    $state = Get-PlateLogRepairState
    if ($Action -eq 'Status') { Show-PlateLogRepairStatus $state; return }
    $lockPath = Get-UninstallPath (Join-Path $state.Config 'update.lock')
    if (Test-Path -LiteralPath $lockPath) { Assert-PlateLogRepairProtected $lockPath }
    try { $lock = [IO.File]::Open($lockPath,'OpenOrCreate','ReadWrite','None') }
    catch { throw 'Finish the current PlateLog update or repair before trying again.' }
    try {
        Assert-PlateLogRepairUpdateIdle $state.Config
        $state = Get-PlateLogRepairState
        if ($Action -eq 'Restart') { Invoke-PlateLogRepairRestart $state }
        elseif ($Action -eq 'Firewall') { Invoke-PlateLogRepairFirewall $state }
        elseif ($Action -eq 'RenewCertificate') { Invoke-PlateLogRepairCertificateRenewal $state }
    } finally { $lock.Dispose() }
}

if ($LoadOwnershipHelpers) { return }
if ($PSVersionTable.PSEdition -ne 'Desktop') { throw 'Use elevated Windows PowerShell 5.1.' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (!([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))) {
    throw 'Run PlateLog Setup as administrator to use repair.'
}
if ($Operation) { Invoke-PlateLogRepair $Operation; return }

while ($true) {
    Write-Host ''
    Write-Host 'Repair and configure PlateLog'
    Write-Host '1. Check status'
    Write-Host '2. Start or restart PlateLog'
    Write-Host '3. Add a firewall rule'
    Write-Host '4. Reset the PlateLog Admin passphrase'
    Write-Host '5. Renew the PlateLog-generated HTTPS certificate'
    $choice = Read-Host 'Choose an action, or press Enter to close'
    if (!$choice) { return }
    $action = switch ($choice) { '1' { 'Status' } '2' { 'Restart' } '3' { 'Firewall' } '4' { 'ResetAdmin' } '5' { 'RenewCertificate' } }
    if (!$action) { Write-Host 'Choose a number from 1 to 5.'; continue }
    try { Invoke-PlateLogRepair $action }
    catch { Write-Host $_.Exception.Message -ForegroundColor Red }
}
