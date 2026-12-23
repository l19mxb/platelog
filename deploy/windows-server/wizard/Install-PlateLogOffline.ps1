#Requires -Version 5.1
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Install')]
    [Parameter(ParameterSetName = 'Resume')]
    [string]$RequestPath,
    [Parameter(Mandatory, ParameterSetName = 'Resume')]
    [switch]$Resume,
    [Parameter(Mandatory, ParameterSetName = 'Cleanup')]
    [switch]$Cleanup,
    [Parameter(ParameterSetName = 'Resume')]
    [Parameter(ParameterSetName = 'Cleanup')]
    [switch]$KeepConsole,
    [Parameter(Mandatory, ParameterSetName = 'Verify')]
    [switch]$VerifyMedia
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
. (Join-Path $PSScriptRoot 'PlateLogFirewall.ps1')
. (Join-Path $PSScriptRoot 'PlateLogSetupRecovery.ps1')

# This sidecar pins the 4be60f5 Windows package and the approved PSF installer.
$packageName = 'PlateLog-Windows-Offline.zip'
$packageSha = '6198429c5fe233f31892b2f71bf01d02067db2adf42eb68e5db978b6d581f48d'
$installerName = 'python-3.15.3-amd64.exe'
$installerSha = 'fe13ff24929b14629d05df373260205465162c847e940ecd00afe7a30b182403'
$platformPython = Join-Path $env:ProgramFiles 'Python315\python.exe'
$enrollment = Join-Path $env:ProgramFiles 'PlateLog'
$dedicatedRuntime = Join-Path $enrollment 'python'
$package = Join-Path $enrollment 'server'
$media = Join-Path $enrollment 'media'
$configuration = Join-Path $env:ProgramData 'PlateLog\config'

function Assert-FileHash([string]$Path, [string]$Hash) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Missing $(Split-Path -Leaf $Path). Keep it beside the setup wizard."
    }
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "The file must be a regular file: $Path"
    }
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Hash) {
        throw "SHA-256 mismatch for $(Split-Path -Leaf $Path). Use the approved handover files."
    }
}

function Test-WizardMedia {
    $source = Join-Path $PSScriptRoot $packageName
    $installer = Join-Path $PSScriptRoot $installerName
    $checksum = Join-Path $PSScriptRoot "$packageName.sha256"
    if (!(Test-Path -LiteralPath $checksum -PathType Leaf)) {
        throw "Missing $packageName.sha256. Copy all the files from the approved handover together."
    }
    $expectedLine = "$packageSha  $packageName"
    if ((Get-Content -LiteralPath $checksum -Raw).Trim() -ne $expectedLine) {
        throw 'The supplied ZIP checksum is for a different release. Use the approved wizard handover.'
    }
    Assert-FileHash $source $packageSha
    Assert-FileHash $installer $installerSha
    [pscustomobject]@{ Package=$source; PythonInstaller=$installer }
}

function Assert-LocalPath([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:\\[^\\]') { throw "Choose a folder on a local drive: $Path" }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($full))
    if ($drive.DriveType -ne [IO.DriveType]::Fixed -or !$drive.IsReady -or $drive.DriveFormat -ne 'NTFS') {
        throw "Choose a fixed local NTFS drive: $full"
    }
    for ($parent = $full; $parent; $parent = [IO.Path]::GetDirectoryName($parent)) {
        $item = Get-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue
        if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or !$item.PSIsContainer)) {
            throw "Choose a folder without links or files in its path: $parent"
        }
    }
    return $full
}

function Get-RegisteredPython {
    $registered = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Python\PythonCore\3.15\InstallPath' -ErrorAction SilentlyContinue
    return [string]$registered.ExecutablePath
}

function Assert-FreshTargets([string]$DataDirectory, [string]$VerifiedPackageZip) {
    $data = Assert-SetupDataPath $DataDirectory $enrollment $configuration
    $null = Assert-LocalPath $enrollment
    $null = Assert-LocalPath $configuration
    Assert-DataAndStartupFree $data
    $preservedPython = $null
    if (Test-Path -LiteralPath $enrollment) {
        $entries = @(Get-ChildItem -LiteralPath $enrollment -Force)
        if ($entries.Count) {
            $candidate = Join-Path $dedicatedRuntime 'python.exe'
            if ($entries.Count -ne 1 -or $entries[0].FullName -ine $dedicatedRuntime -or (Get-RegisteredPython) -ine $candidate) {
                throw 'PlateLog files already exist. Use the IT upgrade or recovery procedure.'
            }
            $null = Assert-LocalPath $dedicatedRuntime
            if (!(Test-ApprovedPython $candidate $VerifiedPackageZip)) {
                throw 'The retained Python installation failed validation. Ask IT to repair the approved Python runtime before setup.'
            }
            $preservedPython = $candidate
        }
    }
    return [pscustomobject]@{ DataDirectory=$data; PreservedPython=$preservedPython }
}

function Assert-DataAndStartupFree([string]$Data) {
    if (Test-Path -LiteralPath $data) {
        throw "The data folder already exists: $data. Choose a new folder for a fresh installation."
    }
    if ((Test-Path -LiteralPath $configuration) -or
        (Get-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -ErrorAction SilentlyContinue) -or
        (Get-Service -Name 'PlateLog' -ErrorAction SilentlyContinue)) {
        throw 'PlateLog files, a task, or a service already exist. Use the IT upgrade or recovery procedure.'
    }
    $systemDisk = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($enrollment))
    $dataDisk = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($data))
    if ($systemDisk.AvailableFreeSpace -lt 512MB -or $dataDisk.AvailableFreeSpace -lt 256MB) {
        throw 'There is too little space to install. Free space on the app or data drive and try again.'
    }
    $activeListener = @(Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue)
    if ($activeListener.Count) { throw 'TCP 443 is already in use. IT needs to free the HTTPS port before setup.' }
}

function Confirm-StagedPackage([string]$Zip) {
    # Bind the on-disk manifest to the trusted ZIP before running extracted code.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($Zip)
    try {
        $entry = $archive.GetEntry('SHA256SUMS.txt')
        if (!$entry) { throw 'The verified package does not have an application manifest.' }
        $stream = $entry.Open()
        try { $expected = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash }
        finally { $stream.Dispose() }
    } finally { $archive.Dispose() }
    Assert-FileHash (Join-Path $package 'SHA256SUMS.txt') $expected
    $setup = Join-Path $package 'Setup.ps1'
    # Verify the verifier itself before using it to check all other members.
    $setupLine = @(Get-Content -LiteralPath (Join-Path $package 'SHA256SUMS.txt') | Where-Object { $_ -cmatch '^[a-fA-F0-9]{64}  Setup\.ps1$' })
    if ($setupLine.Count -ne 1) { throw 'The verified manifest does not identify Setup.ps1.' }
    Assert-FileHash $setup $setupLine[0].Substring(0,64)
    & $setup -VerifyOnly | Out-Host
}

function Write-Stage([int]$Step, [string]$Message, [string]$Result = 'Running', [hashtable]$Details = @{}) {
    $state = @{ Step=$Step; Message=$Message; Result=$Result; Details=$Details }
    $state | ConvertTo-Json -Depth 4 -Compress | Set-Content -LiteralPath $statusFile -Encoding UTF8
    if ($Result -eq 'Failed') {
        Write-Host "$Message" -ForegroundColor Red
    } else {
        Write-Host ""
        Write-Host "[$Step/6] $Message" -ForegroundColor Cyan
    }
}

function Get-RuntimePolicy([string]$VerifiedPackageZip) {
    # The outer wizard already verified this ZIP against its pinned SHA-256.
    # Read the policy without extracting installation files before preflight.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($VerifiedPackageZip)
    try {
        $entry = $zip.GetEntry('app/platelog/runtime_policy.py')
        if (!$entry) { throw 'The verified package is missing its runtime policy.' }
        $reader = [IO.StreamReader]::new($entry.Open())
        try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally { $zip.Dispose() }
}

function Test-ApprovedPython([string]$Path, [string]$VerifiedPackageZip) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    if ($VerifiedPackageZip) {
        $policy = (Get-RuntimePolicy $VerifiedPackageZip) + "`nprint(validate_production_runtime())"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($policy))
    }
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($VerifiedPackageZip) {
            "import base64; exec(compile(base64.b64decode('$encoded'), '<PlateLog runtime policy>', 'exec'))" |
                & $Path -I -B - 2>&1 | Out-Host
        } else {
            & $Path -I -B (Join-Path $package 'setup\bootstrap_admin.py') --check-runtime 2>&1 | Out-Host
        }
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $old
    }
}

function Get-WizardRuntime([string]$Installer, [string]$LogDirectory) {
    $candidates = @($platformPython, (Get-RegisteredPython)) | Where-Object { $_ } | Select-Object -Unique
    $programPrefix = $env:ProgramFiles.TrimEnd('\') + '\'
    foreach ($candidate in $candidates) {
        if (![IO.Path]::IsPathRooted($candidate)) { continue }
        $candidate = [IO.Path]::GetFullPath($candidate)
        if (!$candidate.StartsWith($programPrefix, [StringComparison]::OrdinalIgnoreCase) -or
            !(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $null = Assert-LocalPath (Split-Path -Parent $candidate)
        if (Test-ApprovedPython $candidate) {
            Write-Host "Using approved Python at $candidate."
            return $candidate
        }
        Write-Host 'The installed Python did not pass the PlateLog runtime check.'
    }
    $pythonLog = Join-Path $LogDirectory 'python-install.log'
    if (Test-Path -LiteralPath $dedicatedRuntime) {
        throw 'The retained Python installation is incomplete. Use the approved Python installer to repair it, then resume PlateLog Setup.'
    }
    $arguments = '/quiet /norestart InstallAllUsers=1 Include_launcher=0 PrependPath=0 Include_test=0 Include_pip=1 TargetDir="{0}" /log "{1}"' -f $dedicatedRuntime, $pythonLog
    Write-Host "Installing the approved offline CPython 3.15.3 runtime into $dedicatedRuntime..."
    Write-Host "Python installer details: $pythonLog"
    $setup = Start-Process -FilePath $Installer -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
    if ($setup.ExitCode -eq 3010) { throw "Python requested a restart. Restart the server and review $pythonLog with the IT recovery instructions." }
    if ($setup.ExitCode -ne 0) { throw "Python installation failed with exit code $($setup.ExitCode). See $pythonLog." }
    $python = Join-Path $dedicatedRuntime 'python.exe'
    if (!(Test-ApprovedPython $python)) { throw 'The installed Python did not pass the PlateLog runtime check.' }
    return $python
}

function Test-LocalPlateLog([string]$Python, [string]$Site, [string]$CertificateState) {
    # Use normal certificate verification with the saved trust bundle. Connect
    # over loopback so a fresh offline server does not need DNS ready yet.
    $cert = Get-Content -LiteralPath $CertificateState -Raw | ConvertFrom-Json
    $bundle = [string]$cert.TrustBundlePath
    $code = @'
import http.client, json, socket, ssl, sys, time

site, ca = sys.argv[1:]
context = ssl.create_default_context(cafile=None if ca == "-" else ca)
deadline = time.monotonic() + 120
previous_error = None
while True:
    try:
        with socket.create_connection(("127.0.0.1", 443), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname=site) as channel:
                channel.sendall(f"GET /healthz HTTP/1.1\r\nHost: {site}\r\nConnection: close\r\n\r\n".encode("ascii"))
                with http.client.HTTPResponse(channel) as response:
                    response.begin()
                    health = json.loads(response.read(16384))
                    if response.status == 200 and health.get("status") == "ready" and health.get("mode") == "production" and health.get("recovery_hold") is False:
                        print("Local HTTPS check passed (ready, production).")
                        break
                    raise ValueError("The server did not report ready in production mode.")
    except (OSError, ValueError, http.client.HTTPException) as error:
        description = f"{type(error).__name__}: {error}"
        if description != previous_error:
            print(f"Waiting for local HTTPS: {description}", flush=True)
            previous_error = description
        if time.monotonic() >= deadline:
            print(f"Local HTTPS check failed: {description}", file=sys.stderr)
            sys.exit(1)
        time.sleep(2)
'@
    # Pass the optional argument unambiguously through Windows PowerShell 5.1.
    $caArgument = if ($bundle) { $bundle } else { '-' }
    $code | & $Python -I -B - $Site $caArgument | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'PlateLog did not become ready over local HTTPS. Use Repair and configure to check startup. Keep the setup log.' }
}

function Write-StartupEvidence {
    try {
        $task = Get-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -ErrorAction SilentlyContinue
        if ($task) {
            $run = Get-ScheduledTaskInfo -TaskName 'PlateLog' -TaskPath '\'
            Write-Host ("Startup task state: {0}. Last result: {1} (0x{1:X}). Last run: {2:o}." -f $task.State,$run.LastTaskResult,$run.LastRunTime)
        } else { Write-Host 'The PlateLog startup task was not registered.' }
        $listeners = @(Get-NetTCPConnection -LocalPort 443,8766 -State Listen -ErrorAction SilentlyContinue)
        if ($listeners.Count) {
            $listeners | Select-Object LocalAddress,LocalPort,OwningProcess | Format-Table -AutoSize | Out-Host
        } else { Write-Host 'There were no listeners on TCP 443 or TCP 8766.' }
    } catch {
        Write-Warning "Windows startup details could not be read. $($_.Exception.Message)"
    }
}

if ($VerifyMedia) {
    $null = Test-WizardMedia
    Write-Output 'Verified the exact offline package and approved Python installer.'
    exit 0
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (!([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))) {
    throw 'Open the setup wizard as administrator.'
}

if ($RequestPath) { $runDirectory = Split-Path -Parent $RequestPath }
else {
    $localApp = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    $runDirectory = Join-Path $localApp ('PlateLog Setup\' + [guid]::NewGuid().ToString('n'))
    $null = New-Item -ItemType Directory -Path $runDirectory -Force
}
$statusFile = Join-Path $runDirectory 'status.json'
$log = Join-Path $runDirectory 'Setup.log'
$step = 0
$started = $false
$success = $false
$options = $null
$attempt = $null
$journalLock = $null
try {
    $Host.UI.RawUI.WindowTitle = 'PlateLog Setup - PowerShell log'
    if ($RequestPath) {
        $options = Import-Clixml -LiteralPath $RequestPath
        Remove-Item -LiteralPath $RequestPath -ErrorAction Stop
    }
    $null = Start-Transcript -LiteralPath $log
    $started = $true

    $step = 1
    Write-Stage $step 'Checking handover files and installation paths'
    $journalLock = Open-SetupJournalLock
    $attempt = Get-SetupAttempt
    if ($Cleanup) {
        if (!$attempt) { throw 'There is no interrupted Windows Setup to clean up.' }
        $null = Move-FailedSetupFolders $attempt $enrollment $configuration
        exit 0
    }
    $inputMedia = Test-WizardMedia
    $savedZip = Join-Path $media $packageName
    $savedInstaller = Join-Path $media $installerName
    $settingsPath = Join-Path $configuration 'installation.json'
    $configured = $false
    if ($Resume) {
        if (!$attempt -or $attempt.Phase -cnotin 'Staged','Configured','Starting','Verified') {
            throw 'This attempt cannot safely resume. Use Clean up failed setup.'
        }
        $data = Assert-SetupDataPath $attempt.DataDirectory $enrollment $configuration
        if ($attempt.Enrollment -ine (Get-UninstallPath $enrollment) -or $attempt.ConfigurationDirectory -ine (Get-UninstallPath $configuration) -or
            $attempt.PackageHash -cne $packageSha) { throw 'Resume needs the original approved setup release and installation paths.' }
        Assert-SetupFolder $package $attempt.Id
        Assert-SetupFolder $media $attempt.Id
        Assert-FileHash $savedZip $packageSha
        Assert-FileHash $savedInstaller $installerSha
        Confirm-StagedPackage $savedZip
        $configured = $attempt.Phase -ne 'Staged'
        if ($configured) {
            Assert-SetupFolder $configuration $attempt.Id
            Assert-SetupFolder $data $attempt.Id
            $settings = Read-InstallRecord $settingsPath
            if ($settings.DataDirectory -cne $data -or $settings.ConfigurationDirectory -ine $configuration -or
                $settings.SiteName -cne $attempt.SiteName -or
                $settings.CameraTransport -cne $(if (@($attempt.CameraFirewallAddresses | Where-Object { $_ }).Count) { 'https' } else { 'off' })) {
                throw 'The installed settings do not match this setup attempt. Ask IT to review them before continuing.'
            }
            $options = $attempt
        } else {
            if (!$options -or $data -ine (Assert-SetupDataPath $options.DataDirectory $enrollment $configuration)) {
                throw 'Re-enter the setup details using the original data folder.'
            }
            Assert-DataAndStartupFree $data
        }
    } else {
        if ($attempt) { throw 'An unfinished setup was found. Open Resume setup or Clean up failed setup.' }
        $targets = Assert-FreshTargets $options.DataDirectory $inputMedia.Package
        $data = $targets.DataDirectory
    }
    $staffAddresses = @()
    $cameraAddresses = @()
    if ($options.StaffFirewallAddresses) {
        $staffAddresses = @(ConvertTo-PlateLogFirewallScope ($options.StaffFirewallAddresses -join ','))
    }
    if ($options.CameraFirewallAddresses) {
        $cameraAddresses = @(ConvertTo-PlateLogFirewallScope ($options.CameraFirewallAddresses -join ','))
        if (!$configured -and (Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue)) {
            throw 'TCP 8766 is already in use. Clear the camera HTTPS port or leave camera HTTPS off.'
        }
    }
    $address = $null
    $isAddress = [Net.IPAddress]::TryParse($options.SiteName, [ref]$address)
    if (($isAddress -and $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) -or
        $options.SiteName.Length -gt 253 -or
        $options.SiteName -notmatch '^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$') {
        throw 'Enter a local DNS name or IPv4 address without https:// or a port.'
    }
    if (!$configured -and $options.CertificateMode -eq 'ITManaged') {
        foreach ($file in @($options.CertificatePath, $options.PrivateKeyPath) + @($options.TrustBundlePath | Where-Object { $_ })) {
            if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Certificate file is missing: $file" }
        }
    } elseif ($options.CertificateMode -notin 'ITManaged','PlateLogGenerated') {
        throw 'Choose an approved certificate option in the wizard.'
    }
    if (!$configured -and ($options.AdminPassword -isnot [SecureString] -or $options.AdminPassword.Length -lt 14)) {
        throw 'Use an Admin passphrase of at least 14 characters.'
    }

    if (!$attempt) {
        $attempt = [pscustomobject]@{Version=1; Id=[guid]::NewGuid().ToString('n'); Phase='Preparing';
            PackageHash=$packageSha; DataDirectory=$data; Enrollment=$enrollment; ConfigurationDirectory=$configuration;
            SiteName=$options.SiteName; CertificateMode=$options.CertificateMode;
            StaffFirewallAddresses=$staffAddresses; CameraFirewallAddresses=$cameraAddresses}
        Save-SetupAttempt $attempt
    }

    if (!$configured) {
        $setup = Join-Path $package 'Setup.ps1'
        if (!$Resume) {
            $step = 2
            Write-Stage $step 'Preparing folders and verifying the application'
            if (!(Test-Path -LiteralPath $enrollment)) { $null = New-Item -ItemType Directory -Path $enrollment }
            New-SetupOwnedFolder $media $attempt.Id
            New-SetupOwnedFolder $package $attempt.Id
            [IO.File]::Copy($inputMedia.Package, $savedZip, $false)
            [IO.File]::Copy($inputMedia.PythonInstaller, $savedInstaller, $false)
            Assert-FileHash $savedZip $packageSha
            Assert-FileHash $savedInstaller $installerSha
            Expand-Archive -LiteralPath $savedZip -DestinationPath $package
            Confirm-StagedPackage $savedZip
            $attempt.Phase = 'Staged'
            Save-SetupAttempt $attempt
        }

        $step = 3
        Write-Stage $step 'Checking Python and installing it if needed'
        if ($targets.PreservedPython) {
            $python = $targets.PreservedPython
            if (!(Test-ApprovedPython $python)) { throw 'The retained Python installation changed during setup.' }
            Write-Host "Using approved Python at $python."
        } else {
            $python = Get-WizardRuntime $savedInstaller $runDirectory
        }

        $step = 4
        Write-Stage $step 'Installing PlateLog and configuring its certificate'
        $attempt.SiteName = $options.SiteName
        $attempt.CertificateMode = $options.CertificateMode
        $attempt.StaffFirewallAddresses = $staffAddresses
        $attempt.CameraFirewallAddresses = $cameraAddresses
        $attempt.Phase = 'Installing'
        Save-SetupAttempt $attempt
        $parameters = @{
            NonInteractive=$true; AdminPassword=$options.AdminPassword; PythonPath=$python
            SiteName=$options.SiteName; DataDirectory=$data; ConfigurationDirectory=$configuration
            CertificateMode=$options.CertificateMode; OfflinePackagePath=$savedZip; PythonInstallerPath=$savedInstaller
            EnableCamera=[bool]$cameraAddresses.Count
            SetupAttemptId=$attempt.Id
        }
        if ($options.CertificateMode -eq 'ITManaged') {
            $parameters.CertificatePath = $options.CertificatePath
            $parameters.PrivateKeyPath = $options.PrivateKeyPath
            if ($options.TrustBundlePath) { $parameters.TrustBundlePath = $options.TrustBundlePath }
        } else {
            $parameters.CertificateDays = [int]$options.CertificateDays
        }
        $installed = @(& $setup @parameters | Where-Object { $_.Result -eq 'Ready' })
        if ($installed.Count -ne 1) { throw 'The native PlateLog installer did not report a ready configuration.' }
        $options.AdminPassword.Dispose()
        $options.AdminPassword = $null
        $parameters.AdminPassword = $null
        if ($installed[0].SettingsPath -ine $settingsPath) { throw 'Setup returned an unexpected settings path.' }
        $attempt.Phase = 'Configured'
        Save-SetupAttempt $attempt
    }

    $step = 5
    Write-Stage $step 'Registering the Windows startup task'
    $task = Get-OwnedStartupTask $package $settingsPath
    if ($task -and $attempt.Phase -cnotin 'Starting','Verified') {
        throw 'The existing task was not registered by this setup attempt.'
    }
    if ($attempt.Phase -ne 'Verified') {
        $attempt.Phase = 'Starting'
        Save-SetupAttempt $attempt
    }
    if (!$task) {
        & (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $settingsPath -EnableCamera:([bool]$cameraAddresses.Count) | Out-Host
    } elseif ($Resume -and $task.State -in 'Running','Queued' -and $attempt.Phase -ne 'Verified') {
        Stop-ScheduledTask -TaskName 'PlateLog' -TaskPath '\' -ErrorAction Stop
        Wait-PlateLogStopped $package
    }
    if (!$task -or $task.State -ne 'Running' -or $attempt.Phase -ne 'Verified') {
        Start-ScheduledTask -TaskName 'PlateLog' -TaskPath '\'
    }

    $step = 6
    Write-Stage $step 'Verifying local PlateLog HTTPS'
    $certificateState = Join-Path $configuration 'certificate.json'
    $venvPython = Join-Path $package '.venv\Scripts\python.exe'
    $settings = Read-InstallRecord $settingsPath
    Test-LocalPlateLog $venvPython $settings.SiteName $certificateState
    $attempt.Phase = 'Verified'
    Save-SetupAttempt $attempt

    $networkWarnings = @()
    $firewallRules = @(
        @{Name='PlateLog-Staff-HTTPS'; DisplayName='PlateLog staff HTTPS'; Port=443; Addresses=$staffAddresses},
        @{Name='PlateLog-Camera-HTTPS'; DisplayName='PlateLog camera HTTPS'; Port=8766; Addresses=$cameraAddresses}
    )
    foreach ($rule in $firewallRules) {
        if (!$rule.Addresses.Count) { continue }
        try {
            $listener = @(Get-NetTCPConnection -LocalPort $rule.Port -State Listen -ErrorAction Stop)
            if (!$listener.Count) { throw "TCP $($rule.Port) is not listening." }
            Add-PlateLogFirewallRule @rule
            Write-Host "Windows Firewall rule $($rule.Name) created for $($rule.Addresses -join ', ')."
        } catch {
            $message = "TCP $($rule.Port) needs network configuration. $($_.Exception.Message)"
            $networkWarnings += $message
            Write-Warning $message
        }
    }
    $cert = Get-Content -LiteralPath $certificateState -Raw | ConvertFrom-Json
    $details = @{
        Url="https://$($settings.SiteName)/"; CertificateMode=$options.CertificateMode
        PublicCertificate=$cert.PublicCertificatePath; CertificateSHA256=$cert.PublicCertificateSHA256
        NetworkWarnings=$networkWarnings
    }
    if ($details.PublicCertificate) { Write-Host "Workstation certificate: $($details.PublicCertificate)" }
    Write-Host "PlateLog URL: $($details.Url)"
    Clear-SetupAttempt
    Write-Stage $step 'PlateLog is ready' 'Complete' $details
    $success = $true
} catch {
    $failure = $_.Exception.Message
    if ($step -ge 5) { Write-StartupEvidence }
    if ($attempt -and !$Cleanup -and $step -ge 2) {
        $failure += ' Reopen PlateLog Setup to resume or clean up the failed attempt.'
    }
    if ($failure) { Write-Stage $step $failure 'Failed' }
} finally {
    if ($journalLock) { $journalLock.Dispose() }
    if ($options -and $options.AdminPassword -is [SecureString]) { $options.AdminPassword.Dispose() }
    if ($started) { $null = Stop-Transcript }
    if ($KeepConsole) {
        Write-Host "Setup log: $log"
        $null = Read-Host 'Press Enter to close'
    }
}
if (!$success) { exit 1 }
