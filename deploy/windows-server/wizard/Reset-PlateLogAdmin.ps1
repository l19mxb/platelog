#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Elevated)

$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
if ($PSVersionTable.PSEdition -ne 'Desktop') { throw 'Use Windows PowerShell 5.1.' }

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$administrator = [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (!$administrator) {
    if ($Elevated) { throw 'Windows Administrator access is required to reset the PlateLog Admin passphrase.' }
    $arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}" -Elevated' -f $PSCommandPath
    $process = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -ArgumentList $arguments -Wait -PassThru
    exit $process.ExitCode
}

$exitCode = 0
try {
    . (Join-Path $PSScriptRoot 'Repair-PlateLogOffline.ps1') -LoadOwnershipHelpers
    $state = Get-PlateLogRepairState
    $lockPath = Get-UninstallPath (Join-Path $state.Config 'update.lock')
    if (Test-Path -LiteralPath $lockPath) { Assert-PlateLogRepairProtected $lockPath }
    try { $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch { throw 'The PlateLog maintenance lock is unavailable. Finish the current maintenance task first.' }
    try {
        Assert-PlateLogRepairUpdateIdle $state.Config
        $state = Get-PlateLogRepairState
        Assert-PlateLogRepairManifest $state.Package

        $database = Get-UninstallPath (Join-Path $state.Data 'platelog.sqlite3')
        if (!(Test-Path -LiteralPath $database -PathType Leaf)) {
            throw 'The configured PlateLog database is missing. Use the backup recovery instructions.'
        }
        foreach ($suffix in '-wal','-shm','-journal') {
            $null = Get-UninstallPath ($database + $suffix)
        }
        $bootstrap = Join-Path $state.Package 'setup\bootstrap_admin.py'
        & $state.Python -I -B $bootstrap --check-runtime --data-dir $state.Data | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'The approved runtime or data location did not pass validation.' }

        # Verify existing production state without constructing Store or creating a database.
        $check = @'
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

with closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
    settings = dict(db.execute('SELECT name,value FROM settings WHERE name IN (?,?)',
                               ('production_initialized', 'admin_password')))
verifier = settings.get('admin_password')
if settings.get('production_initialized') != 'true' or not isinstance(verifier, str) or not re.fullmatch('[0-9a-f]{32}:[0-9a-f]{128}', verifier):
    sys.exit('The database has no configured production Admin account.')
'@
        $null = Invoke-PlateLogRepairPython $state.Python $check @($database) 10

        Write-Host 'Reset PlateLog Admin passphrase'
        Write-Host "Site: $($state.Settings.SiteName)"
        Write-Host 'Existing Admin sessions will end. Operator accounts keep their current passwords.'
        Write-Host 'Use at least 14 characters and up to 1,024 UTF-8 bytes.'
        Push-Location -LiteralPath (Join-Path $state.Package 'app')
        try {
            # Match the installed launcher. -I would omit the manifest-verified
            # application directory from Python's module search path.
            & $state.Python -E -s -B -m platelog admin-password --data-dir $state.Data
            if ($LASTEXITCODE -ne 0) { throw 'The PlateLog Admin passphrase was not reset.' }
        } finally { Pop-Location }
    } finally { $lock.Dispose() }
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $exitCode = 1
} finally {
    if ($Elevated) { $null = Read-Host 'Press Enter to close' }
}
exit $exitCode
