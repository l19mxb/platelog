#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$SettingsPath = (Join-Path $env:ProgramData 'PlateLog\config\installation.json'),
    [switch]$EnableCamera,
    [string[]]$StaffAlias = @(),
    [string]$Timezone,
    [switch]$ResumeAfterRecovery,
    [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'setup\CertificateSetup.ps1')
$null = Get-PlateLogFullPath $SettingsPath
$settings = Get-Content -LiteralPath $SettingsPath -Raw | ConvertFrom-Json
if ($settings.SchemaVersion -ne 1 -or [IO.Path]::GetFullPath($settings.PackageDirectory).TrimEnd('\') -ne [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')) {
    throw 'The installation settings do not belong to this package directory.'
}
$certificatePath = Join-Path $settings.ConfigurationDirectory 'certificate.json'
$null = Get-PlateLogFullPath $certificatePath
$certificate = Get-Content -LiteralPath $certificatePath -Raw | ConvertFrom-Json
if ($certificate.SchemaVersion -ne 1 -or $certificate.ServerName -ne $settings.SiteName) { throw 'Certificate and installation settings disagree.' }
if (!$Timezone) { $Timezone = if ($settings.PSObject.Properties['Timezone']) { $settings.Timezone } else { 'Australia/Sydney' } }
$cameraTransport = if ($PSBoundParameters.ContainsKey('EnableCamera')) { if ($EnableCamera) { 'https' } else { 'off' } }
    elseif ($settings.PSObject.Properties['CameraTransport']) { $settings.CameraTransport } else { 'off' }
if ($cameraTransport -notin 'off','https') { throw 'Production camera transport must be off or HTTPS.' }
if (!$PSBoundParameters.ContainsKey('StaffAlias') -and $settings.PSObject.Properties['StaffAliases']) { $StaffAlias = @($settings.StaffAliases) }
$bindAddress=$null
if (![Net.IPAddress]::TryParse([string]$settings.ListenAddress,[ref]$bindAddress) -or $bindAddress.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) { throw 'Use an IPv4 bind address in the installation settings.' }
$null=Get-PlateLogServerName $settings.SiteName
$staffPort=0;$cameraPort=0
if (![int]::TryParse([string]$settings.StaffPort,[ref]$staffPort) -or $staffPort -lt 1 -or $staffPort -gt 65535 -or
    ![int]::TryParse([string]$settings.CameraPort,[ref]$cameraPort) -or $cameraPort -lt 1 -or $cameraPort -gt 65535) { throw 'Use valid TCP ports in the installation settings.' }
if ($cameraTransport -ne 'off' -and $staffPort -eq $cameraPort) { throw 'Staff and camera ports must differ.' }
if (![IO.Path]::IsPathRooted($settings.DataDirectory)) { throw 'Use an absolute local data directory.' }
$dataDirectory=[IO.Path]::GetFullPath($settings.DataDirectory).TrimEnd('\')
if ($dataDirectory.StartsWith('\\')) { throw 'Keep the SQLite data directory on a local disk. Use approved shares only for reports and backups.' }

$hold = $settings.PSObject.Properties['RecoveryHold'] -and $settings.RecoveryHold -eq $true -and !$ResumeAfterRecovery
$arguments = @('-E','-s','-B','-m','platelog','run','--host',$settings.ListenAddress,
    '--port',[string]$settings.StaffPort,'--allowed-host',$settings.SiteName,'--data-dir',$settings.DataDirectory,
    '--timezone',$Timezone,'--tls-cert',$certificate.CertificatePath,'--tls-key',$certificate.PrivateKeyPath,
    '--camera-transport',$cameraTransport,'--camera-port',[string]$settings.CameraPort)
if ($hold) { $arguments += '--recovery-hold'; Write-Host 'Recovery hold: staff access only. Camera intake and background jobs are disabled.' }
if ($settings.PSObject.Properties['RecoveryProfilePath'] -and $settings.RecoveryProfilePath) {
    $arguments += @('--recovery-config',(Get-PlateLogFullPath $settings.RecoveryProfilePath))
}
foreach ($aliasName in $StaffAlias) { $arguments += @('--staff-alias',$aliasName) }
$runtimeSid = Get-PlateLogRuntimeSid $settings.RuntimeSid
$python = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -ErrorAction Stop).ProviderPath
& $python -I -B (Join-Path $PSScriptRoot 'setup\bootstrap_admin.py') --check-runtime --timezone $Timezone --data-dir $dataDirectory | Out-Host
if ($LASTEXITCODE) { throw 'The production runtime or timezone is invalid.' }
$null = Test-PlateLogCertificate $python (Join-Path $PSScriptRoot 'setup\check_certificate.py') $certificate.CertificatePath $certificate.PrivateKeyPath $settings.SiteName $certificate.TrustBundlePath
if (!(Test-Path -LiteralPath (Join-Path $settings.DataDirectory 'platelog.sqlite3') -PathType Leaf)) { throw 'The configured PlateLog database is missing.' }
if ($VerifyOnly) { [pscustomobject]@{Result='Verified';Started=$false;RuntimeSid=$runtimeSid.Value;SettingsPath=$SettingsPath}; return }
if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne $runtimeSid.Value) { throw 'Run PlateLog as the configured runtime account. Administrators may use -VerifyOnly, then start the approved scheduled task or supervisor.' }
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
if ([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'The production runtime must not have an administrative token.' }
$previousSecrets = @{}
$secretValues = @{}
if ($settings.PSObject.Properties['RuntimeSecretsPath'] -and $settings.RuntimeSecretsPath) {
    $secretsPath = Get-PlateLogFullPath $settings.RuntimeSecretsPath
    $configRoot = (Get-PlateLogFullPath $settings.ConfigurationDirectory).TrimEnd('\') + '\'
    if (!$secretsPath.StartsWith($configRoot,[StringComparison]::OrdinalIgnoreCase)) { throw 'Runtime secrets must be in the protected configuration folder.' }
    if ((Get-Item -LiteralPath $secretsPath).Length -gt 16777216) { throw 'The protected runtime secret file is too large.' }
    $secrets = Get-Content -LiteralPath $secretsPath -Raw | ConvertFrom-Json
    if ($secrets.schema_version -ne 1 -or !$secrets.PSObject.Properties['values'] -or $null -eq $secrets.values) { throw 'The protected runtime secret file is invalid.' }
    foreach ($item in $secrets.values.PSObject.Properties) {
        if ($item.Name -cnotmatch '^(?:PLATELOG_AXIS_RELAY_PASSWORD_|PLATELOG_SMTP_PASSWORD_)[A-Z0-9_]{1,48}$' -or
            $item.Value -isnot [string] -or [Text.Encoding]::UTF8.GetByteCount($item.Value) -gt 16384 -or $item.Value.Contains([char]0)) {
            throw 'The protected runtime secret file contains an unsupported variable.'
        }
    }
    foreach ($item in $secrets.values.PSObject.Properties) { $secretValues[$item.Name] = $item.Value }
}
$python = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -ErrorAction Stop).ProviderPath
$previousPreference = $ErrorActionPreference
$nativeExitCode = $null
Push-Location -LiteralPath (Join-Path $PSScriptRoot 'app')
try {
    foreach ($name in $secretValues.Keys) {
        $previousSecrets[$name] = [Environment]::GetEnvironmentVariable($name,'Process')
        [Environment]::SetEnvironmentVariable($name,$secretValues[$name],'Process')
    }
    # Windows PowerShell 5.1 treats redirected stderr as error records, including
    # normal Uvicorn INFO messages. Keep forwarding logs and use the exit status
    # to distinguish a server failure from an informational message.
    $ErrorActionPreference = 'Continue'
    & $python @arguments
    $nativeExitCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $previousPreference; Pop-Location
    foreach ($name in $previousSecrets.Keys) { [Environment]::SetEnvironmentVariable($name,$previousSecrets[$name],'Process') }
}
if ($null -eq $nativeExitCode -or $nativeExitCode -ne 0) { throw 'PlateLog exited with an error. Check the service logs or download diagnostics.' }
