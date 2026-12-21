#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Elevated, [switch]$LoadUninstallOwnershipHelpers)

$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'

function Test-Within([string]$Path, [string]$Root) {
    $Path -ieq $Root -or $Path.StartsWith($Root + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-UninstallPath([string]$Path) {
    if ($Path -notmatch '^[a-zA-Z]:\\[^\\]' -or $Path.Substring(2) -match '[:*?<>"|]') {
        throw "Expected an absolute local path: $Path"
    }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $root = [IO.Path]::GetPathRoot($full)
    if ($full -ine $Path.TrimEnd('\') -or $full.Length -le $root.Length) {
        throw "Expected a dedicated, canonical path: $Path"
    }
    $drive = [IO.DriveInfo]::new($root)
    if (!$drive.IsReady -or $drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') {
        throw "Uninstall requires fixed local NTFS storage: $full"
    }
    for ($entry = $full; $entry; $entry = [IO.Path]::GetDirectoryName($entry)) {
        try { $attributes = [IO.File]::GetAttributes($entry) }
        catch [IO.FileNotFoundException] { continue }
        catch [IO.DirectoryNotFoundException] { continue }
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Review the link or junction in this uninstall path: $entry"
        }
    }
    $full
}

function Read-InstallRecord([string]$Path) {
    $file = Get-Item -LiteralPath (Get-UninstallPath $Path) -Force
    if ($file.PSIsContainer -or $file.Length -gt 1MB) { throw "Unexpected PlateLog record: $Path" }
    Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Assert-OwnedDirectory([string]$Path, [switch]$Data) {
    $info = Get-Item -LiteralPath (Get-UninstallPath $Path) -Force
    if (!$info.PSIsContainer) { throw "Expected a dedicated PlateLog folder: $Path" }
    $acl = Get-Acl -LiteralPath $info.FullName
    $runtime = @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.IdentityReference.Value -eq 'S-1-5-19' -and $_.AccessControlType -eq 'Allow' })
    $expected = if ($Data) { [Security.AccessControl.FileSystemRights]::Modify }
        else { [Security.AccessControl.FileSystemRights]::ReadAndExecute }
    if (!$acl.AreAccessRulesProtected -or $runtime.Count -ne 1 -or
        ($runtime[0].FileSystemRights -band $expected) -ne $expected) {
        throw "This folder does not have the expected PlateLog installation permissions: $Path"
    }
}

function Assert-PlainTree([string]$Path) {
    $root = Get-UninstallPath $Path
    if (![IO.Directory]::Exists($root)) {
        if ([IO.File]::Exists($root)) { throw "Expected a PlateLog folder: $root" }
        return
    }
    $folders = [Collections.Generic.Stack[string]]::new()
    $folders.Push($root)
    while ($folders.Count) {
        foreach ($entry in Get-ChildItem -LiteralPath ($folders.Pop()) -Force) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Review the link or junction inside the uninstall folder: $($entry.FullName)"
            }
            if ($entry.PSIsContainer) { $folders.Push($entry.FullName) }
        }
    }
}

function Get-OwnedStartupTask([string]$Package, [string]$SettingsPath) {
    if (Get-Service -Name 'PlateLog' -ErrorAction SilentlyContinue) {
        throw 'A Windows service named PlateLog exists. Use its own removal procedure.'
    }
    $task = Get-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -ErrorAction SilentlyContinue
    if (!$task) { return }
    $powershell = Join-Path $PSHOME 'powershell.exe'
    $launcher = Join-Path $Package 'Start-PlateLog.ps1'
    $base = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -SettingsPath "{1}"' -f $launcher, $SettingsPath
    $arguments = @($base, "$base -EnableCamera", "$base -ResumeAfterRecovery", "$base -EnableCamera -ResumeAfterRecovery")
    if ($task.Description -cne "PlateLog Windows Server startup; settings=$SettingsPath" -or
        $task.Principal.UserId -notin 'S-1-5-19','NT AUTHORITY\LOCAL SERVICE','LOCAL SERVICE' -or
        $task.Principal.LogonType -ne 'ServiceAccount' -or $task.Principal.RunLevel -ne 'Limited' -or
        @($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -ine $powershell -or
        $task.Actions[0].WorkingDirectory -ine $Package -or $task.Actions[0].Arguments -cnotin $arguments) {
        throw 'The PlateLog startup task did not match this installation. Ask IT to review it.'
    }
    $task
}

function Get-OwnedFirewallRules {
    $definitions = @{
        'PlateLog-Staff-HTTPS' = @{ Display = 'PlateLog staff HTTPS'; Port = '443' }
        'PlateLog-Camera-HTTPS' = @{ Display = 'PlateLog camera HTTPS'; Port = '8766' }
    }
    foreach ($rule in Get-NetFirewallRule -PolicyStore PersistentStore | Where-Object { $_.Name -and $definitions.ContainsKey($_.Name) }) {
        $expected = $definitions[$rule.Name]
        $filter = @($rule | Get-NetFirewallPortFilter)
        $ports = @($filter[0].LocalPort)
        if ($rule.Group -cne 'PlateLog' -or $rule.DisplayName -cne $expected.Display -or
            $rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or $rule.Profile -ne 'Any' -or
            $rule.EdgeTraversalPolicy -ne 'Block' -or $filter.Count -ne 1 -or
            $filter[0].Protocol -notin 'TCP','6' -or $ports.Count -ne 1 -or $ports[0] -ne $expected.Port) {
            throw "The local firewall rule $($rule.Name) did not match the wizard rule. Ask IT to review it."
        }
        $rule
    }
}

function Wait-PlateLogStopped([string]$Package) {
    $python = Join-Path $Package '.venv\Scripts\python.exe'
    $launcher = Join-Path $Package 'Start-PlateLog.ps1'
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    do {
        $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'powershell.exe'" | Where-Object {
            $_.ExecutablePath -ieq $python -or
            ($_.CommandLine -and ($_.CommandLine.IndexOf($python, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                $_.CommandLine.IndexOf($launcher, [StringComparison]::OrdinalIgnoreCase) -ge 0))
        })
        if (!$processes.Count) { return }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'A PlateLog process is still running. Close its launcher and retry. No files were removed.'
}

function Get-UninstallChoice {
    Write-Host ''
    Write-Host '1. Remove PlateLog and keep data and settings'
    Write-Host '2. Remove PlateLog and erase its data and settings'
    Write-Host 'Enter to cancel'
    $choice = Read-Host 'Choice'
    if ($choice -eq '1') {
        if ((Read-Host 'Type REMOVE PLATELOG to continue') -ceq 'REMOVE PLATELOG') { return 'Keep' }
    } elseif ($choice -eq '2') {
        if ((Read-Host 'Type DELETE PLATELOG DATA to permanently erase the folders shown') -ceq 'DELETE PLATELOG DATA') {
            return 'Wipe'
        }
    }
    'Cancel'
}

function Remove-PlateLogTree([string]$Path) {
    $full = Get-UninstallPath $Path
    if (Test-Path -LiteralPath $full) {
        Write-Host "Removing $full"
        Remove-Item -LiteralPath $full -Recurse -Force
    }
}

function Invoke-PlateLogUninstall([string]$ProgramFiles, [string]$ProgramData) {
    $enrollment = Get-UninstallPath (Join-Path $programFiles 'PlateLog')
    $package = Get-UninstallPath (Join-Path $enrollment 'server')
    $media = Get-UninstallPath (Join-Path $enrollment 'media')
    $config = Get-UninstallPath (Join-Path $programData 'PlateLog\config')
    $settingsPath = Join-Path $config 'installation.json'
    if (!(Test-Path -LiteralPath $settingsPath -PathType Leaf)) {
        throw 'No completed Windows Setup installation was found. Use the saved setup log for a partial install.'
    }
    Assert-OwnedDirectory $config
    if (Test-Path -LiteralPath $package) { Assert-OwnedDirectory $package }
    $settings = Read-InstallRecord $settingsPath
    $marker = Read-InstallRecord (Join-Path $config 'certificate-setup.json')
    $data = Get-UninstallPath $settings.DataDirectory
    if ($settings.SchemaVersion -ne 1 -or $settings.RuntimeSid -ne 'S-1-5-19' -or
        $settings.PackageDirectory -ine $package -or $settings.ConfigurationDirectory -ine $config -or
        $marker.Owner -cne 'PlateLog certificate setup' -or $marker.SchemaVersion -ne 1 -or
        (Test-Within $data $enrollment) -or (Test-Within $enrollment $data) -or
        (Test-Within $data $config) -or (Test-Within $config $data) -or
        (Test-Within $data $env:SystemRoot) -or (Test-Within $env:SystemRoot $data)) {
        throw 'The installation paths do not match the Windows Setup wizard. No changes were made.'
    }

    $null = Get-OwnedStartupTask $package $settingsPath
    $rules = @(Get-OwnedFirewallRules)
    Write-Host 'PlateLog Uninstall'
    Write-Host "Application:   $package"
    Write-Host "Setup media:   $media"
    Write-Host "Data:          $data"
    Write-Host "Configuration: $config"
    Write-Host 'Both options remove the app, startup task and these local wizard firewall rules:'
    if ($rules.Count) { $rules | ForEach-Object { Write-Host "  $($_.DisplayName)" } }
    else { Write-Host '  No local PlateLog wizard firewall rules found.' }
    Write-Host 'Erase includes everything in the data and configuration folders shown.'
    Write-Host 'Python, Windows trust and files outside the listed folders are retained.'
    Write-Host 'Finish any running archive, backup or update before proceeding.'
    $choice = Get-UninstallChoice
    if ($choice -eq 'Cancel') { Write-Host 'Cancelled. No changes were made.'; return }

    $targets = @($package, $media)
    if ($choice -eq 'Wipe') {
        $targets = @($data) + $targets + @($config)
        if (Test-Path -LiteralPath $data) { Assert-OwnedDirectory $data -Data }
    }
    foreach ($record in Get-ChildItem -LiteralPath $config -Filter 'certificate*.json' -File -Force) {
        if ($record.Name -eq 'certificate-setup.json') { continue }
        $certificate = Read-InstallRecord $record.FullName
        if ($certificate.Mode -ne 'ITManaged') { continue }
        foreach ($material in @($certificate.CertificatePath, $certificate.PrivateKeyPath, $certificate.TrustBundlePath)) {
            if ($material -and @($targets | Where-Object { Test-Within $material $_ }).Count) {
                throw "IT-managed certificate material is inside a removal folder: $material"
            }
        }
    }
    foreach ($target in $targets) {
        if (Test-Within $PSScriptRoot $target) { throw 'Run Uninstall from the extracted setup ZIP outside the installation folders.' }
        $null = Get-UninstallPath $target
    }

    $lockPath = Get-UninstallPath (Join-Path $config 'update.lock')
    try { $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch { throw 'The PlateLog update lock is unavailable. Finish any update before removing PlateLog.' }
    try {
        $updateStatus = Join-Path $config 'update-status.json'
        if ((Test-Path -LiteralPath $updateStatus) -and
            (Read-InstallRecord $updateStatus).state -in 'preparing','applying','attention') {
            throw 'Resolve the pending PlateLog update or rollback before uninstalling.'
        }
        foreach ($target in $targets) { Assert-PlainTree $target }
        $task = Get-OwnedStartupTask $package $settingsPath
        if ($task) {
            Write-Host 'Stopping the PlateLog startup task'
            $wasRunning = $task.State -eq 'Running'
            Disable-ScheduledTask -InputObject $task | Out-Null
            if ($wasRunning) { Stop-ScheduledTask -InputObject $task }
        }
        Wait-PlateLogStopped $package
        foreach ($target in $targets) { Assert-PlainTree $target }
        foreach ($rule in Get-OwnedFirewallRules) {
            Write-Host "Removing firewall rule $($rule.Name)"
            Remove-NetFirewallRule -InputObject $rule
        }
        if ($task) {
            $verifiedTask = Get-OwnedStartupTask $package $settingsPath
            if ($verifiedTask) { Unregister-ScheduledTask -InputObject $verifiedTask -Confirm:$false }
        }
        foreach ($target in $targets | Where-Object { $_ -ine $config }) { Remove-PlateLogTree $target }
    } finally { $lock.Dispose() }

    if ($choice -eq 'Wipe') { Remove-PlateLogTree $config }
    if ([IO.Directory]::Exists($enrollment) -and !(Get-ChildItem -LiteralPath $enrollment -Force)) {
        [IO.Directory]::Delete((Get-UninstallPath $enrollment), $false)
    }
    Write-Host ''
    Write-Host 'PlateLog was removed.'
    if ($choice -eq 'Keep') {
        Write-Host "Retained data: $data"
        Write-Host "Retained configuration: $config"
        Write-Host 'Use the recovery guide to bring these records back into service.'
    } else {
        Write-Host 'The listed data and configuration folders were erased.'
        if (Get-ChildItem -LiteralPath $enrollment -Force -ErrorAction SilentlyContinue | Where-Object Name -ne 'python') {
            Write-Host "Review retained files in $enrollment with IT before reinstalling. It may contain update recovery copies."
        } else { Write-Host 'Run Setup from this ZIP to start fresh.' }
    }
}

if ($LoadUninstallOwnershipHelpers) { return }
if ($PSVersionTable.PSEdition -ne 'Desktop') { throw 'Use Windows PowerShell 5.1.' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$administrator = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (!$administrator) {
    if ($Elevated) { throw 'Administrator access is required to uninstall PlateLog.' }
    $arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}" -Elevated' -f $PSCommandPath
    $process = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -ArgumentList $arguments -Wait -PassThru
    exit $process.ExitCode
}

$exitCode = 0
try {
    $programFiles = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)
    $programData = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)
    Invoke-PlateLogUninstall $programFiles $programData
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $exitCode = 1
} finally {
    if ($Elevated) { $null = Read-Host 'Press Enter to close' }
}
exit $exitCode
