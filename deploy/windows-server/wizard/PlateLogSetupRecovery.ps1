#Requires -Version 5.1

. (Join-Path $PSScriptRoot 'Uninstall-PlateLog.ps1') -LoadUninstallOwnershipHelpers

function Get-SetupJournalRoot {
    Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)) 'PlateLog-Windows-Setup'
}

function Open-SetupJournalLock {
    $root = Get-UninstallPath (Get-SetupJournalRoot)
    $administrators = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    if (![IO.Directory]::Exists($root)) {
        $private = [Security.AccessControl.DirectorySecurity]::new()
        $private.SetOwner($administrators)
        $private.SetAccessRuleProtection($true,$false)
        foreach ($sid in @($administrators,$system)) {
            $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
            $private.AddAccessRule($rule)
        }
        $null = [IO.Directory]::CreateDirectory($root, $private)
    }
    $acl = Get-Acl -LiteralPath $root
    $rules = @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    if (!$acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin @($administrators.Value,$system.Value) -or
        $rules.Count -ne 2 -or @($rules | Where-Object { $_.IdentityReference.Value -notin @($administrators.Value,$system.Value) -or
            $_.AccessControlType -ne 'Allow' -or $_.FileSystemRights -ne 'FullControl' -or
            $_.InheritanceFlags -ne 'ContainerInherit, ObjectInherit' }).Count) {
        throw 'The PlateLog Setup state folder does not have the expected private permissions. Ask IT to review it.'
    }
    $lock = Get-UninstallPath (Join-Path $root 'setup.lock')
    try { [IO.File]::Open($lock,'OpenOrCreate','ReadWrite','None') }
    catch [IO.IOException] { throw 'Another PlateLog Setup operation is running. Wait for it to finish and reopen Setup.' }
}

function Get-SetupAttempt {
    $path = Get-UninstallPath (Join-Path (Get-SetupJournalRoot) 'pending.json')
    if (!(Test-Path -LiteralPath $path)) { return }
    $attempt = Read-InstallRecord $path
    if ($attempt.Version -ne 1 -or $attempt.Id -cnotmatch '^[a-f0-9]{32}$' -or
        $attempt.PackageHash -cnotmatch '^[a-f0-9]{64}$' -or
        $attempt.Phase -cnotin 'Preparing','Staged','Installing','Configured','Starting','Verified','Cleaning') {
        throw 'The setup journal is invalid. Ask IT to review it.'
    }
    $attempt
}

function Save-SetupAttempt($Attempt) {
    $root = Get-SetupJournalRoot
    $path = Get-UninstallPath (Join-Path $root 'pending.json')
    $temp = Join-Path $root ('journal-' + [guid]::NewGuid().ToString('n') + '.tmp')
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes(($Attempt | ConvertTo-Json -Depth 5 -Compress))
    try {
        $stream = [IO.File]::Open($temp,'CreateNew','Write','None')
        try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($temp,$path,[NullString]::Value) }
        else { [IO.File]::Move($temp,$path) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

function Clear-SetupAttempt {
    [IO.File]::Delete((Get-UninstallPath (Join-Path (Get-SetupJournalRoot) 'pending.json')))
}

function Assert-SetupDataPath([string]$Data, [string]$Enrollment, [string]$Config) {
    $path = Get-UninstallPath $Data
    foreach ($blocked in @($Enrollment,$Config,$env:SystemRoot,(Get-SetupJournalRoot))) {
        if ((Test-Within $path $blocked) -or (Test-Within $blocked $path)) {
            throw 'Choose a dedicated data folder separate from Windows, the app and configuration folders.'
        }
    }
    $path
}

function New-SetupOwnedFolder([string]$Path, [string]$Id) {
    $null = New-Item -ItemType Directory -Path $Path -ErrorAction Stop
    $marker = Join-Path $Path 'setup-attempt.json'
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes((@{Id=$Id} | ConvertTo-Json -Compress))
    $stream = [IO.File]::Open($marker,'CreateNew','Write','None')
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}

function Assert-SetupFolder([string]$Path, [string]$Id) {
    $marker = Join-Path (Get-UninstallPath $Path) 'setup-attempt.json'
    if (!(Test-Path -LiteralPath $marker -PathType Leaf) -or (Read-InstallRecord $marker).Id -cne $Id) {
        throw "This folder could not be identified as part of the failed setup. Ask IT to review it: $Path"
    }
}

function Move-FailedSetupFolders($Attempt, [string]$Enrollment, [string]$Config) {
    if ($Attempt.Phase -eq 'Verified') { throw 'PlateLog passed startup. Resume setup to finish it, or use Uninstall for the installed system.' }
    $data = Assert-SetupDataPath $Attempt.DataDirectory $Enrollment $Config
    if ($Attempt.Enrollment -ine (Get-UninstallPath $Enrollment) -or $Attempt.ConfigurationDirectory -ine (Get-UninstallPath $Config)) {
        throw 'The setup journal targets changed. No files were moved.'
    }
    $package = Get-UninstallPath (Join-Path $Enrollment 'server')
    $media = Get-UninstallPath (Join-Path $Enrollment 'media')
    $settings = Join-Path $Config 'installation.json'
    $task = Get-OwnedStartupTask $package $settings
    if ($task -and $Attempt.Phase -cnotin 'Starting','Cleaning') {
        throw 'The journal did not record a startup registration. The existing task was left alone.'
    }
    $folderMoves = @()
    foreach ($path in @($package,$media,$data,$Config)) {
        $destination = if ($path -in @($package,$media)) {
            $Enrollment + '.failed-' + (Split-Path -Leaf $path) + '-' + $Attempt.Id
        } else { $path + '.failed-setup-' + $Attempt.Id }
        $destination = Get-UninstallPath $destination
        if (Test-Path -LiteralPath $destination) {
            if ((Test-Path -LiteralPath $path) -or $Attempt.Phase -ne 'Cleaning') {
                throw "A recovery destination already exists: $destination"
            }
            Assert-SetupFolder $destination $Attempt.Id
            continue
        }
        if (Test-Path -LiteralPath $path) {
            Assert-SetupFolder $path $Attempt.Id
            Assert-PlainTree $path
            $folderMoves += @{ Path=$path; Destination=$destination }
        }
    }
    if ($task) { Assert-SetupFolder $package $Attempt.Id }
    $folderMoves | ForEach-Object { Write-Host "Keep $($_.Path) at $($_.Destination)" }
    if ($task) { Write-Host 'Stop and remove the failed setup startup task.' }
    Write-Host 'Python, external certificates and unrelated files will stay in place.'
    if ((Read-Host 'Type CLEAN FAILED SETUP to continue') -cne 'CLEAN FAILED SETUP') { return $false }
    $Attempt.Phase = 'Cleaning'
    Save-SetupAttempt $Attempt
    if ($task) {
        $null = Get-OwnedStartupTask $package $settings
        if ($task.State -in 'Running','Queued') { Stop-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -ErrorAction Stop }
        Wait-PlateLogStopped $package
        $null = Get-OwnedStartupTask $package $settings
        Unregister-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -Confirm:$false -ErrorAction Stop
    } else { Wait-PlateLogStopped $package }
    foreach ($move in $folderMoves) {
        Assert-SetupFolder $move.Path $Attempt.Id
        Assert-PlainTree $move.Path
        $null = Get-UninstallPath $move.Destination
        # A same-volume rename keeps the original ACL and preserves all files.
        [IO.Directory]::Move($move.Path,$move.Destination)
    }
    Clear-SetupAttempt
    Write-Host 'Failed setup was cleared. Reopen PlateLog Setup to install again.'
    return $true
}
