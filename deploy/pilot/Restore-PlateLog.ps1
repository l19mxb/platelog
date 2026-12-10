#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BackupPath,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$BackupSHA256,
    [Parameter(Mandatory)][string]$TargetDirectory,
    [string]$RuntimeAccount = 'NT AUTHORITY\LOCAL SERVICE'
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$approvedPythonSHA256 = '06e225a228191b0f4d1dcf6905fbb21bf9f6970d13a2ec63137ab9bee76f15aa'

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

$backup = Safe-Path $BackupPath
$target = Safe-Path $TargetDirectory
if (!(Test-Path -LiteralPath $backup -PathType Leaf)) { throw 'The backup file is missing.' }
if (Test-Path -LiteralPath $target) { throw 'Choose a fresh restore target; existing files are never overwritten.' }
if ((Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash -ne $BackupSHA256) { throw 'Backup checksum does not match the independently trusted SHA-256.' }
$runtimeSid = if ($RuntimeAccount -match '^S-1-') { [Security.Principal.SecurityIdentifier]::new($RuntimeAccount) }
    else { ([Security.Principal.NTAccount]::new($RuntimeAccount)).Translate([Security.Principal.SecurityIdentifier]) }
if ($runtimeSid.Value -in 'S-1-1-0','S-1-5-11','S-1-5-18','S-1-5-32-544') { throw 'Use a dedicated non-administrator runtime identity.' }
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
    if ($manifest.kind -ne 'platelog-full-recovery' -or $manifest.format -ne 1 -or $manifest.backup_id -notmatch '^[a-f0-9]{32}$') { throw 'Unsupported full recovery backup.' }
    foreach ($role in 'package_zip','python_installer') {
        $items = @($manifest.components.assets | Where-Object {$_.role -eq $role})
        if ($items.Count -ne 1) { throw 'The backup lacks a unique offline package or Python installer.' }
        $asset = $items[0]
        if ($asset.member -cne ('runtime/assets/'+$role+'.bin') -or $asset.sha256 -cnotmatch '^[a-f0-9]{64}$') { throw 'Unsupported bootstrap asset path or checksum.' }
        $entry = $zip.GetEntry($asset.member)
        if (!$entry -or $entry.Length -gt 2147483648) { throw 'A bootstrap asset is missing or too large.' }
        $destination = Join-Path $media $(if($role -eq 'package_zip'){'PlateLog-IT-Pilot.zip'}else{'python-3.15.2-amd64.exe'})
        $source = $entry.Open(); $writer = [IO.File]::Open($destination,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try { $source.CopyTo($writer); $writer.Flush($true) } finally { $writer.Dispose(); $source.Dispose() }
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne $asset.sha256) { throw 'A bootstrap asset checksum failed.' }
    }
} finally { $zip.Dispose() }
$installer = Join-Path $media 'python-3.15.2-amd64.exe'
if ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $approvedPythonSHA256) { throw 'The backup does not contain the approved official Python 3.15.2 x64 installer.' }
$packageZip = Join-Path $media 'PlateLog-IT-Pilot.zip'
$package = Join-Path $target 'package'
$zip = [IO.Compression.ZipFile]::OpenRead($packageZip)
try {
    $seen = @{}
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName -notmatch '^(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+$' -or
            ($entry.FullName -split '/') -contains '..' -or $seen.ContainsKey($entry.FullName)) { throw 'The offline package has unsafe or duplicate members.' }
        $seen[$entry.FullName] = $true
    }
} finally { $zip.Dispose() }
Expand-Archive -LiteralPath $packageZip -DestinationPath $package
. (Join-Path $package 'setup\CertificateSetup.ps1')
& (Join-Path $package 'Setup.ps1') -VerifyOnly
if (!$?) { throw 'Offline package verification failed.' }
$runtime = Join-Path $target 'python'
$installArgs = '/quiet /norestart InstallAllUsers=1 Include_launcher=0 PrependPath=0 Include_test=0 Include_pip=1 TargetDir="{0}" /log "{1}"' -f $runtime,(Join-Path $target 'python-install.log')
$process = Start-Process -FilePath $installer -ArgumentList $installArgs -WindowStyle Hidden -PassThru -Wait
if ($process.ExitCode -notin 0,3010) { throw 'The approved offline Python installation failed.' }
$python = Join-Path $runtime 'python.exe'
& $python -I -B (Join-Path $package 'setup\bootstrap_admin.py') --check-runtime
if ($LASTEXITCODE) { throw 'The restored Python runtime did not pass validation.' }
& $python -I -B -m venv (Join-Path $package '.venv')
if ($LASTEXITCODE) { throw 'Virtual environment creation failed.' }
$appPython = Join-Path $package '.venv\Scripts\python.exe'
& $appPython -I -m pip --isolated --disable-pip-version-check --no-input install --no-index --no-cache-dir --only-binary=:all: --require-hashes --no-compile --find-links (Join-Path $package 'wheels') -r (Join-Path $package 'requirements.offline.txt')
if ($LASTEXITCODE) { throw 'Offline dependency restoration failed.' }
& $appPython -I -m pip --isolated --disable-pip-version-check check
if ($LASTEXITCODE) { throw 'Restored dependency verification failed.' }
Push-Location -LiteralPath (Join-Path $package 'app')
try {
    & $appPython -E -s -B -m platelog recovery-restore --backup $backup --backup-sha256 $BackupSHA256 --target-dir $target --runtime-account $RuntimeAccount --runtime-sid $runtimeSid.Value
    if ($LASTEXITCODE) { throw 'Full backup validation or content restoration failed. The target remains isolated; no service was started.' }
} finally { Pop-Location }
Set-PlateLogRestrictedAcl $target $runtimeSid
Set-PlateLogRestrictedAcl $package $runtimeSid
Set-PlateLogRestrictedAcl (Join-Path $target 'python') $runtimeSid
Set-PlateLogRestrictedAcl $media $runtimeSid
Set-PlateLogRestrictedAcl (Join-Path $target 'config') $runtimeSid
Set-PlateLogRestrictedAcl (Join-Path $target 'data') $runtimeSid -Modify
foreach ($directory in Get-ChildItem -LiteralPath (Join-Path $target 'data') -Directory -Recurse -Force) {
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'A restored data directory became a link.' }
    Set-PlateLogRestrictedAcl $directory.FullName $runtimeSid -Modify
}
Write-Host 'Restore completed in recovery hold. No listener, startup task, firewall rule or trust-store change was made.'
Write-Host 'Validate external file paths, certificates, DNS, runtime permissions and saved rules before resuming.'
Write-Host "Staff-only start: & '$package\Start-PlateLog.ps1' -SettingsPath '$target\config\installation.json'"
Write-Host 'Only after IT acceptance, add -ResumeAfterRecovery and configure the approved startup supervisor.'
