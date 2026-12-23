#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string]$FixtureParent)

$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'PlateLogSetupRecovery.ps1')

$fixture = Join-Path (Get-UninstallPath $FixtureParent) ('setup-recovery-test-' + [guid]::NewGuid().ToString('n'))
$null = New-Item -ItemType Directory -Path $fixture
function Get-SetupJournalRoot { Join-Path $fixture 'journal' }
function Wait-PlateLogStopped([string]$Package) {}
function Read-Host([string]$Prompt) { $script:choice }
function Get-OwnedStartupTask([string]$Package, [string]$SettingsPath) {
    if ($script:task -eq 'foreign') { throw 'Foreign task' }
    if ($script:task) { [pscustomobject]@{State=$script:task} }
}
function Stop-ScheduledTask { $script:task = 'Ready' }
function Unregister-ScheduledTask { $script:task = $null }

function Assert-Condition([bool]$Value,[string]$Description) {
    if (!$Value) { throw $Description }
}

$enrollment = Join-Path $fixture 'app'
$config = Join-Path $fixture 'config'
$data = Join-Path $fixture 'data'
$package = Join-Path $enrollment 'server'
$media = Join-Path $enrollment 'media'
$python = Join-Path $enrollment 'python'
$null = New-Item -ItemType Directory -Path (Get-SetupJournalRoot),$enrollment,$python
$ownedId = [guid]::NewGuid().ToString('n')
$attempt = [pscustomobject]@{Version=1; Id=$ownedId; Phase='Staged'; PackageHash=('a'*64);
    DataDirectory=$data; Enrollment=$enrollment; ConfigurationDirectory=$config}
New-SetupOwnedFolder $package $ownedId
New-SetupOwnedFolder $media $ownedId
Save-SetupAttempt $attempt
Assert-Condition ((Get-SetupAttempt).Phase -eq 'Staged') 'The staged receipt cannot be read.'

# Python failed before the application data or task existed.
$choice = ''
$task = $null
Assert-Condition (!(Move-FailedSetupFolders $attempt $enrollment $config)) 'Cleanup proceeded without approval.'
Assert-Condition (Test-Path -LiteralPath $package) 'Cancelled cleanup changed the staged app.'
$choice = 'CLEAN FAILED SETUP'
Assert-Condition (Move-FailedSetupFolders $attempt $enrollment $config) 'Early cleanup failed.'
Assert-Condition (!(Test-Path -LiteralPath $package)) 'Early cleanup still blocks reinstall.'
Assert-Condition (Test-Path -LiteralPath $python -PathType Container) 'Early cleanup touched Python.'
Assert-Condition ($null -eq (Get-SetupAttempt)) 'Cleanup left pending state.'

# HTTPS startup failed after the task and native files were created.
$attempt.Id = [guid]::NewGuid().ToString('n')
$attempt.Phase = 'Starting'
foreach ($path in @($package,$media,$config,$data)) { New-SetupOwnedFolder $path $attempt.Id }
$sentinel = Join-Path $data 'platelog.sqlite3'
Set-Content -LiteralPath $sentinel -Value 'fixture with retained data'
Save-SetupAttempt $attempt
$task = 'foreign'
try { $null = Move-FailedSetupFolders $attempt $enrollment $config; throw 'Unsafe cleanup passed.' }
catch { if ($_.Exception.Message -cne 'Foreign task') { throw } }
Assert-Condition (Test-Path -LiteralPath $sentinel) 'An unrelated task did not protect the installation.'
$task = 'Running'
Assert-Condition (Move-FailedSetupFolders $attempt $enrollment $config) 'Late cleanup failed.'
Assert-Condition (!$task) 'Cleanup did not unregister the matched task.'
$retained = Join-Path ($data + '.failed-setup-' + $attempt.Id) 'platelog.sqlite3'
Assert-Condition ((Get-Content -LiteralPath $retained) -ceq 'fixture with retained data') 'Cleanup did not preserve the failed attempt data.'

# Refuse a folder with a mismatching attempt marker, even when its path matches.
$attempt.Id = [guid]::NewGuid().ToString('n')
$attempt.Phase = 'Installing'
New-SetupOwnedFolder $package $ownedId
Save-SetupAttempt $attempt
try { $null = Move-FailedSetupFolders $attempt $enrollment $config; throw 'Unsafe cleanup passed.' }
catch { if ($_.Exception.Message -notlike 'This folder could not be identified*') { throw } }
Assert-Condition (Test-Path -LiteralPath $package -PathType Container) 'Cleanup moved a directory with the wrong identity.'

# An interrupted cleanup can finish moving the remaining verified folders.
$attempt.Id = $ownedId
$attempt.Phase = 'Cleaning'
New-SetupOwnedFolder $media $attempt.Id
$movedMedia = $enrollment + '.failed-media-' + $attempt.Id + '.prior'
$alreadyMoved = $enrollment + '.failed-media-' + $attempt.Id
# Reuse the original attempt ID for the package marker without a name collision.
[IO.Directory]::Move($alreadyMoved,$movedMedia)
[IO.Directory]::Move($media,$alreadyMoved)
$previousPackage = $enrollment + '.failed-server-' + $attempt.Id
[IO.Directory]::Move($previousPackage,($previousPackage + '.prior'))
Save-SetupAttempt $attempt
Assert-Condition (Move-FailedSetupFolders $attempt $enrollment $config) 'Interrupted cleanup could not finish.'
Assert-Condition (Test-Path -LiteralPath $alreadyMoved -PathType Container) 'Previously preserved media disappeared.'

$attempt.Phase = 'Verified'
Save-SetupAttempt $attempt
try { $null = Move-FailedSetupFolders $attempt $enrollment $config; throw 'Unsafe cleanup passed.' }
catch { if ($_.Exception.Message -notlike 'PlateLog passed startup*') { throw } }

Write-Host "Setup recovery isolated fixtures passed: $fixture"
