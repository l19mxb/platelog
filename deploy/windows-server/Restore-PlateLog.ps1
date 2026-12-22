#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BackupPath,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$BackupSHA256,
    [Parameter(Mandatory)][string]$TargetDirectory,
    [string]$RuntimeAccount = 'NT AUTHORITY\LOCAL SERVICE',
    [string]$PythonPath
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$approvedPythonInstallers = @{
 '06e225a228191b0f4d1dcf6905fbb21bf9f6970d13a2ec63137ab9bee76f15aa'='python-3.15.2-amd64.exe'
 'fe13ff24929b14629d05df373260205465162c847e940ecd00afe7a30b182403'='python-3.15.3-amd64.exe'
}

function Safe-Path([string]$Value) {
    if (![IO.Path]::IsPathRooted($Value)) { throw 'Use an absolute local path.' }
    $full = [IO.Path]::GetFullPath($Value).TrimEnd('\')
    if ($full.StartsWith('\\') -or $full.Length -le 3) { throw 'Use a dedicated local folder, not a share or drive root.' }
    $current = $full
    while ($current) {
        if ((Test-Path -LiteralPath $current) -and ((Get-Item -LiteralPath $current -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Restore locations cannot use symbolic links or junctions.'
        }
        $current = [IO.Path]::GetDirectoryName($current)
    }
    return $full
}

function Private-Folder([string]$Path) {
    $null = [IO.Directory]::CreateDirectory($Path)
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User,
        [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'),[Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

# Inspect only local volume metadata before any target filesystem probes. SQLite
# data cannot be restored onto a mapped share or removable volume.
if (![IO.Path]::IsPathRooted($TargetDirectory)) { throw 'Use an absolute local restore target.' }
$targetFull=[IO.Path]::GetFullPath($TargetDirectory).TrimEnd('\')
if ($targetFull.StartsWith('\\') -or $targetFull.Length -le 3) { throw 'Use a dedicated fixed local restore folder, not a share or drive root.' }
$targetRoot=[IO.Path]::GetPathRoot($targetFull)
$targetDriveType=[IO.DriveInfo]::new($targetRoot).DriveType
if ($targetDriveType -ne [IO.DriveType]::Fixed) { throw 'Restore the SQLite data onto a fixed local volume, not a mapped network or removable drive.' }
$target = Safe-Path $targetFull
$backup = Safe-Path $BackupPath
if (!(Test-Path -LiteralPath $backup -PathType Leaf)) { throw 'The backup file is missing.' }
if ($PythonPath) {
    $providedPython=Safe-Path $PythonPath
    if (!(Test-Path -LiteralPath $providedPython -PathType Leaf)) { throw 'The approved existing Python executable is missing.' }
}
if (Test-Path -LiteralPath $target) { throw 'Choose a fresh restore target; existing files are never overwritten.' }
Write-Host '[1/5] Checking the backup against the trusted SHA-256'
if ((Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash -ne $BackupSHA256) { throw 'Backup checksum does not match the independently trusted SHA-256.' }
$runtimeSid = if ($RuntimeAccount -match '^S-1-') { [Security.Principal.SecurityIdentifier]::new($RuntimeAccount) }
    else { ([Security.Principal.NTAccount]::new($RuntimeAccount)).Translate([Security.Principal.SecurityIdentifier]) }
if ($runtimeSid.Value -in 'S-1-1-0','S-1-5-11','S-1-5-18','S-1-5-32-544') { throw 'Use a dedicated non-administrator runtime identity.' }
Write-Host '[2/5] Preparing the fresh target and verifying the embedded recovery package'
Private-Folder $target
$media = Join-Path $target 'recovery-media'
Private-Folder $media
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($backup)
try {
    $seen = @{}
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName -notmatch '^(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+$' -or
            ($entry.FullName -split '/') -contains '..' -or $seen.ContainsKey($entry.FullName)) { throw 'The backup has unsafe or duplicate members.' }
        $seen[$entry.FullName] = $true
    }
    $manifestEntry = $zip.GetEntry('manifest.json')
    if (!$manifestEntry -or $manifestEntry.Length -gt 268435456) { throw 'The backup recovery manifest is missing or too large.' }
    $reader = [IO.StreamReader]::new($manifestEntry.Open(),[Text.Encoding]::UTF8)
    try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
    $backupFormat = $manifest.format
    if ($manifest.kind -ne 'platelog-full-recovery' -or ($backupFormat -isnot [int] -and $backupFormat -isnot [long]) -or $backupFormat -notin @(1,2) -or $manifest.backup_id -notmatch '^[a-f0-9]{32}$') { throw 'Unsupported full recovery backup.' }
    foreach ($role in 'package_zip','python_installer') {
        $items = @($manifest.components.assets | Where-Object {$_.role -eq $role})
        if ($items.Count -ne 1) { throw 'The backup lacks a unique offline package or Python installer.' }
        $asset = $items[0]
        if ($asset.member -cne ('runtime/assets/'+$role+'.bin') -or $asset.sha256 -cnotmatch '^[a-f0-9]{64}$') { throw 'Unsupported bootstrap asset path or checksum.' }
        $entry = $zip.GetEntry($asset.member)
        if (!$entry -or $entry.Length -gt 2147483648) { throw 'A bootstrap asset is missing or too large.' }
        # New production media uses the supported name; legacy selection follows verified metadata.
        if ($role -eq 'package_zip') { $fileName = 'PlateLog-Windows-Offline.zip' }
        else {
            if (!$approvedPythonInstallers.ContainsKey([string]$asset.sha256)) { throw 'The backup contains an unapproved Python installer.' }
            $fileName = $approvedPythonInstallers[[string]$asset.sha256]
        }
        $destination = Join-Path $media $fileName
        if ($role -eq 'python_installer') { $installer = $destination; $expectedInstallerSHA256 = [string]$asset.sha256 }
        $source = $entry.Open(); $writer = [IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try { $source.CopyTo($writer); $writer.Flush($true) } finally { $writer.Dispose(); $source.Dispose() }
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne $asset.sha256) { throw 'A bootstrap asset checksum failed.' }
    }
} finally { $zip.Dispose() }
if ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $expectedInstallerSHA256) { throw 'The backup does not contain its approved official Python x64 installer.' }
$packageZip = Join-Path $media 'PlateLog-Windows-Offline.zip'
$package = Join-Path $target 'package'
$zip = [IO.Compression.ZipFile]::OpenRead($packageZip)
try {
    $seen = @{}
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName -notmatch '^(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+$' -or
            ($entry.FullName -split '/') -contains '..' -or $seen.ContainsKey($entry.FullName)) { throw 'The offline package has unsafe or duplicate members.' }
        $seen[$entry.FullName] = $true
    }
    $referenceEntry=$zip.GetEntry('SOURCE-REVISION.json')
    if (!$referenceEntry -or $referenceEntry.Length -gt 1048576) { throw 'The offline package runtime reference is missing or oversized.' }
    $reader=[IO.StreamReader]::new($referenceEntry.Open(),[Text.Encoding]::UTF8)
    try { $packageReference=$reader.ReadToEnd()|ConvertFrom-Json } finally { $reader.Dispose() }
} finally { $zip.Dispose() }
if (!$packageReference.PSObject.Properties['python_reference'] -or $packageReference.python_reference -ne '3.15.3') {
    # Only older embedded recovery engines require this compatibility filename.
    $legacyPackage=Join-Path $media 'PlateLog-IT-Pilot.zip'
    [IO.File]::Move($packageZip,$legacyPackage)
    $packageZip=$legacyPackage
}
Expand-Archive -LiteralPath $packageZip -DestinationPath $package
. (Join-Path $package 'setup\CertificateSetup.ps1')
& (Join-Path $package 'Setup.ps1') -VerifyOnly
if (!$?) { throw 'Offline package verification failed.' }
$revision=Get-Content -LiteralPath (Join-Path $package 'SOURCE-REVISION.json') -Raw|ConvertFrom-Json
if ($revision.PSObject.Properties['python_reference'] -and $revision.python_reference -eq '3.15.3' -and $expectedInstallerSHA256 -ne 'fe13ff24929b14629d05df373260205465162c847e940ecd00afe7a30b182403') { throw 'This production package requires its approved Python 3.15.3 installer.' }
if ($revision.PSObject.Properties['python_reference'] -and $revision.python_reference -notin @('3.15.2','3.15.3')) { throw 'The backup package has an unsupported Python runtime reference.' }
$runtime = Join-Path $target 'python'
Write-Host '[3/5] Preparing Python and the offline dependencies'
if ($PythonPath) {
    $python=$providedPython
} else {
    $installArgs = '/quiet /norestart InstallAllUsers=1 Include_launcher=0 PrependPath=0 Include_test=0 Include_pip=1 TargetDir="{0}" /log "{1}"' -f $runtime,(Join-Path $target 'python-install.log')
    $process = Start-Process -FilePath $installer -ArgumentList $installArgs -WindowStyle Hidden -PassThru -Wait
    if ($process.ExitCode -notin 0,3010) { throw 'The approved offline Python installation failed.' }
    $python = Join-Path $runtime 'python.exe'
}
$runtimeRaw=& $python -I -B (Join-Path $package 'setup\bootstrap_admin.py') --check-runtime
if ($LASTEXITCODE) { throw 'The restored Python runtime did not pass validation.' }
$runtimeInfo=($runtimeRaw|Out-String)|ConvertFrom-Json
$expectedVersion=if($revision.PSObject.Properties['python_reference']){[string]$revision.python_reference}else{'3.15.2'}
if ($runtimeInfo.python -ne $expectedVersion) { throw 'The selected existing Python runtime does not match the backup package reference. No data was published.' }
& $python -I -B -m venv (Join-Path $package '.venv')
if ($LASTEXITCODE) { throw 'Virtual environment creation failed.' }
$appPython = Join-Path $package '.venv\Scripts\python.exe'
& $appPython -I -m pip --isolated --disable-pip-version-check --no-input install --no-index --no-cache-dir --only-binary=:all: --require-hashes --no-compile --find-links (Join-Path $package 'wheels') -r (Join-Path $package 'requirements.offline.txt')
if ($LASTEXITCODE) { throw 'Offline dependency restoration failed.' }
& $appPython -I -m pip --isolated --disable-pip-version-check check
if ($LASTEXITCODE) { throw 'Restored dependency verification failed.' }
Write-Host '[4/5] Verifying and restoring database, archive and photo files'
Push-Location -LiteralPath (Join-Path $package 'app')
try {
    & $appPython -E -s -B -m platelog recovery-restore --backup $backup --backup-sha256 $BackupSHA256 --target-dir $target --runtime-account $RuntimeAccount --runtime-sid $runtimeSid.Value
    if ($LASTEXITCODE) { throw 'Full backup validation or content restoration failed. The target remains isolated; no service was started.' }
} finally { Pop-Location }
Write-Host '[5/5] Applying recovery folder permissions'
Set-PlateLogRestrictedAcl $target $runtimeSid
Set-PlateLogRestrictedAcl $package $runtimeSid
if (!$PythonPath) { Set-PlateLogRestrictedAcl (Join-Path $target 'python') $runtimeSid }
Set-PlateLogRestrictedAcl $media $runtimeSid
Set-PlateLogRestrictedAcl (Join-Path $target 'config') $runtimeSid
Set-PlateLogRestrictedAcl (Join-Path $target 'data') $runtimeSid -Modify
foreach ($directory in Get-ChildItem -LiteralPath (Join-Path $target 'data') -Directory -Recurse -Force) {
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'A restored data directory became a link.' }
    Set-PlateLogRestrictedAcl $directory.FullName $runtimeSid -Modify
}
Write-Host 'Restore completed in recovery hold. No listener, startup task, firewall rule or trust-store change was made.'
Write-Host 'Validate external file paths, certificates, DNS, runtime permissions and saved rules before resuming.'
if (Test-Path -LiteralPath (Join-Path $package 'Install-PlateLogTask.ps1')) {
    Write-Host "Register the held task: & '$package\Install-PlateLogTask.ps1' -SettingsPath '$target\config\installation.json'"
    Write-Host "Start the held task: Start-ScheduledTask -TaskName 'PlateLog'"
} else {
    Write-Host 'A legacy package was restored. Keep recovery hold and use the approved non-administrator supervisor for inspection or upgrade before production use.'
}
Write-Host 'Configure the restored Local Service task with Install-PlateLogTask.ps1 and the restored SettingsPath. After acceptance, stop the task, explicitly update it with -UpdateExisting -ResumeAfterRecovery, then start it. Repeat applicable camera flags.'
