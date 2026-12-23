#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Preview)

$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()

$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (!$Preview -and !$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    try {
        $args = '-NoProfile -STA -ExecutionPolicy RemoteSigned -File "{0}"' -f $PSCommandPath
        Start-Process -FilePath $powershell -ArgumentList $args -Verb RunAs -WindowStyle Normal
    } catch {
        [void][Windows.Forms.MessageBox]::Show('Open setup again and approve Windows administrator access.','PlateLog Setup')
    }
    return
}

$worker = Join-Path $PSScriptRoot 'Install-PlateLogOffline.ps1'
$firewallHelper = Join-Path $PSScriptRoot 'PlateLogFirewall.ps1'
$recoveryHelper = Join-Path $PSScriptRoot 'PlateLogSetupRecovery.ps1'
if (@($worker,$firewallHelper,$recoveryHelper | Where-Object { !(Test-Path -LiteralPath $_ -PathType Leaf) }).Count) {
    [void][Windows.Forms.MessageBox]::Show('Extract the complete handover ZIP. Keep the setup scripts together.','PlateLog Setup')
    return
}
. $firewallHelper
. $recoveryHelper

function Get-SetupRestorePath([string]$Value, [string]$Description) {
    $value = $Value.Trim()
    if ($value -notmatch '^[A-Za-z]:\\[^\\]' -or $value -match '[\x00-\x1F"<>|?*]' -or $value.Substring(2).Contains(':')) {
        throw "Choose an absolute local path for $Description."
    }
    $full = [IO.Path]::GetFullPath($value).TrimEnd('\')
    if ($full.Length -le 3) { throw "Choose a file or a folder below the drive root for $Description." }
    return $full
}

function Get-SetupRestoreArguments([string]$Worker, [string]$Backup, [string]$Checksum, [string]$Target) {
    $backup = Get-SetupRestorePath $Backup 'the backup ZIP'
    if ([IO.Path]::GetExtension($backup) -ine '.zip' -or !(Test-Path -LiteralPath $backup -PathType Leaf)) {
        throw 'Choose a PlateLog backup ZIP available as a local file.'
    }
    $hash = [regex]::Match($Checksum.Trim(), '\A(?:sha256:)?([a-fA-F0-9]{64})(?:[ \t]+\*?([^\r\n]+))?\z', 'IgnoreCase')
    if (!$hash.Success) { throw 'Paste the saved 64-character SHA-256 or load its .sha256 file.' }
    if ($hash.Groups[2].Success -and $hash.Groups[2].Value -ine [IO.Path]::GetFileName($backup)) {
        throw 'The checksum file names a different backup ZIP.'
    }
    $target = Get-SetupRestorePath $Target 'the new restore folder'
    if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($target)).DriveType -ne [IO.DriveType]::Fixed) {
        throw 'Choose a new restore folder on a fixed local drive.'
    }
    if (Test-Path -LiteralPath $target) { throw 'Choose a new restore folder. The folder must not already exist.' }
    $policy = if ((Get-ExecutionPolicy) -eq 'AllSigned') { 'AllSigned' } else { 'RemoteSigned' }
    return '-NoProfile -NoExit -ExecutionPolicy {0} -File "{1}" -BackupPath "{2}" -BackupSHA256 {3} -TargetDirectory "{4}"' -f `
        $policy,$Worker,$backup,$hash.Groups[1].Value,$target
}

function Select-SetupRestoreFile($Owner, [string]$Title, [string]$Filter) {
    $dialog = [Windows.Forms.OpenFileDialog]::new()
    try {
        $dialog.Title = $Title
        $dialog.Filter = $Filter
        $dialog.RestoreDirectory = $true
        if ($dialog.ShowDialog($Owner) -eq 'OK') { return $dialog.FileName }
    } finally { $dialog.Dispose() }
}

function Show-SetupRestore([string]$Worker) {
    $restore = [Windows.Forms.Form]::new()
    $tips = [Windows.Forms.ToolTip]::new()
    try {
        $restore.Text = 'Restore a PlateLog backup'
        $restore.StartPosition = 'CenterScreen'
        $restore.ClientSize = [Drawing.Size]::new(702,323)
        $restore.FormBorderStyle = 'FixedDialog'
        $restore.MaximizeBox = $false
        $restore.AutoScaleMode = 'Dpi'
        $restore.Font = [Drawing.Font]::new('Segoe UI',10)
        $restore.BackColor = [Drawing.Color]::White
        $intro = [Windows.Forms.Label]@{
            Text='Restore on the destination server. The recovered installation starts in recovery hold when IT starts it.'
            Location=[Drawing.Point]::new(24,22); Size=[Drawing.Size]::new(654,48)
        }
        $restore.Controls.Add($intro)
        $fields = @(
            @{Name='Backup ZIP'; Top=74; Tip='Choose a verified full recovery ZIP copied to a local drive on this server.'}
            @{Name='Trusted SHA-256'; Top=129; Tip='Use the checksum saved separately from the backup, such as the checksum from Admin Backups.'}
            @{Name='New restore folder'; Top=184; Tip='Enter an absolute path on a fixed local drive. Setup creates the new folder.'}
        )
        $boxes = @{}
        foreach ($field in $fields) {
            $label = [Windows.Forms.Label]@{Text=$field.Name; Location=[Drawing.Point]::new(24,$field.Top); AutoSize=$true}
            $box = [Windows.Forms.TextBox]@{
                Location=[Drawing.Point]::new(24,($field.Top + 22)); Width=508; AccessibleName=$field.Name
            }
            $restore.Controls.AddRange(@($label,$box))
            $tips.SetToolTip($box,$field.Tip)
            $boxes[$field.Name] = $box
        }
        $pick = [Windows.Forms.Button]@{Text='Choose ZIP'; Location=[Drawing.Point]::new(545,94); Size=[Drawing.Size]::new(132,29)}
        $pick.Add_Click({
            $path = Select-SetupRestoreFile $restore 'Choose the full PlateLog backup' 'Backup ZIP (*.zip)|*.zip'
            if ($path) { $boxes['Backup ZIP'].Text = $path }
        })
        $load = [Windows.Forms.Button]@{Text='Load checksum'; Location=[Drawing.Point]::new(545,149); Size=[Drawing.Size]::new(132,29)}
        $load.Add_Click({
            $selected = Select-SetupRestoreFile $restore 'Choose the separately saved SHA-256' 'SHA-256 file (*.sha256)|*.sha256|Text file (*.txt)|*.txt'
            if (!$selected) { return }
            try {
                $selected = Get-SetupRestorePath $selected 'the checksum file'
                if ((Get-Item -LiteralPath $selected).Length -gt 4096) { throw 'Choose the small checksum file saved for this backup.' }
                $boxes['Trusted SHA-256'].Text = [IO.File]::ReadAllText($selected).Trim()
            } catch { [void][Windows.Forms.MessageBox]::Show($restore,$_.Exception.Message,'Restore a PlateLog backup') }
        })
        $boxes['New restore folder'].Width = 653
        $note = [Windows.Forms.Label]@{
            Text='The PowerShell window shows restore progress. Leave it open until the restore finishes.'
            Location=[Drawing.Point]::new(24,243); Size=[Drawing.Size]::new(654,30)
        }
        $start = [Windows.Forms.Button]@{Text='Restore'; Location=[Drawing.Point]::new(449,278); Size=[Drawing.Size]::new(108,32)}
        $cancel = [Windows.Forms.Button]@{Text='Cancel'; Location=[Drawing.Point]::new(568,278); Size=[Drawing.Size]::new(108,32); DialogResult='Cancel'}
        $start.Add_Click({
            try {
                $arguments = Get-SetupRestoreArguments $Worker $boxes['Backup ZIP'].Text $boxes['Trusted SHA-256'].Text $boxes['New restore folder'].Text
                Start-Process -FilePath $powershell -ArgumentList $arguments -WindowStyle Normal
                $restore.Close()
            } catch { [void][Windows.Forms.MessageBox]::Show($restore,$_.Exception.Message,'Restore a PlateLog backup') }
        })
        $restore.Controls.AddRange(@($pick,$load,$note,$start,$cancel))
        $restore.AcceptButton = $start
        $restore.CancelButton = $cancel
        [void]$restore.ShowDialog()
    } finally {
        $tips.Dispose()
        $restore.Dispose()
    }
}

function Show-SetupMenu([bool]$Pending, [bool]$CanResume, [bool]$CanClean) {
    $menu = [Windows.Forms.Form]::new()
    $tips = [Windows.Forms.ToolTip]::new()
    try {
        $menu.Text = 'PlateLog Setup'
        $menu.StartPosition = 'CenterScreen'
        $menu.ClientSize = [Drawing.Size]::new(510,$(if ($Pending) { 408 } else { 304 }))
        $menu.FormBorderStyle = 'FixedDialog'
        $menu.MaximizeBox = $false
        $menu.AutoScaleMode = 'Dpi'
        $menu.Font = [Drawing.Font]::new('Segoe UI',10)
        $menu.BackColor = [Drawing.Color]::White
        $title = [Windows.Forms.Label]::new()
        $title.Text = 'PlateLog Setup'
        $title.Font = [Drawing.Font]::new('Segoe UI',22,[Drawing.FontStyle]::Bold)
        $title.Location = [Drawing.Point]::new(23,19)
        $title.AutoSize = $true
        $menu.Controls.Add($title)
        $actions = @(
            @{ Name='Install'; Label='Install PlateLog'; Top=77; Enabled=(!$Pending); Tip='Set up a fresh offline installation, choose certificates and configure startup.' }
            @{ Name='Restore'; Label='Restore a backup'; Top=129; Enabled=(!$Pending); Tip='Verify a full recovery ZIP and restore it to a fresh folder on this server.' }
            @{ Name='Repair'; Label='Repair and configure'; Top=181; Enabled=(!$Pending); Tip='Check or retry startup, configure Windows Firewall, renew the generated certificate or reset the PlateLog Admin passphrase.' }
            @{ Name='Uninstall'; Label='Uninstall PlateLog'; Top=233; Enabled=(!$Pending); Tip='Remove PlateLog with a choice to keep or erase its data and settings.' }
        )
        if ($Pending) {
            $actions += @(
                @{ Name='Resume'; Label='Resume setup'; Top=285; Enabled=$CanResume; Tip='Recheck the staged installation and continue from the last verified step.' }
                @{ Name='Cleanup'; Label='Clean up failed setup'; Top=337; Enabled=$CanClean; Tip='Review and move the failed setup folders aside, keeping Python and existing backups.' }
            )
        }
        foreach ($action in $actions) {
            $button = [Windows.Forms.Button]::new()
            $button.Text = $action.Label
            $button.Tag = $action.Name
            $button.Enabled = $action.Enabled
            $button.Location = [Drawing.Point]::new(24,$action.Top)
            $button.Size = [Drawing.Size]::new(462,41)
            $button.AccessibleDescription = $action.Tip
            $tips.SetToolTip($button,$action.Tip)
            $button.Add_Click({
                param($sender)
                $sender.FindForm().Tag = $sender.Tag
                $sender.FindForm().Close()
            })
            $menu.Controls.Add($button)
        }
        [void]$menu.ShowDialog()
        return [string]$menu.Tag
    } finally {
        $tips.Dispose()
        $menu.Dispose()
    }
}

$resumeStaged = $null
if (!$Preview) {
    $repair = Join-Path $PSScriptRoot 'Repair-PlateLogOffline.ps1'
    $reset = Join-Path $PSScriptRoot 'Reset-PlateLogAdmin.ps1'
    $uninstall = Join-Path $PSScriptRoot 'Uninstall-PlateLog.ps1'
    if (@($repair,$reset,$uninstall | Where-Object { !(Test-Path -LiteralPath $_ -PathType Leaf) }).Count) {
        [void][Windows.Forms.MessageBox]::Show('Extract the entire PlateLog setup ZIP before opening setup.','PlateLog Setup')
        return
    }
    $attempt = $null
    try {
        if (Test-Path -LiteralPath (Join-Path (Get-SetupJournalRoot) 'pending.json')) {
            $lock = Open-SetupJournalLock
            try { $attempt = Get-SetupAttempt }
            finally { $lock.Dispose() }
        }
    } catch {
        [void][Windows.Forms.MessageBox]::Show($_.Exception.Message,'PlateLog Setup')
        return
    }
    $action = Show-SetupMenu ([bool]$attempt) ($attempt.Phase -cin 'Staged','Configured','Starting','Verified') ($attempt -and $attempt.Phase -cne 'Verified')
    if ($action -eq 'Resume' -and $attempt.Phase -eq 'Staged') {
        $resumeStaged = $attempt
    } elseif ($action -in 'Resume','Cleanup') {
        $arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}" -{1} -KeepConsole' -f $worker,$action
        Start-Process -FilePath $powershell -ArgumentList $arguments -WindowStyle Normal
        return
    }
    if ($action -eq 'Restore') {
        $restoreWorker = Join-Path $PSScriptRoot 'Restore-PlateLog.ps1'
        if (Test-Path -LiteralPath $restoreWorker -PathType Leaf) { Show-SetupRestore $restoreWorker }
        else { [void][Windows.Forms.MessageBox]::Show('Extract the complete Windows Setup ZIP to use Restore a backup.','PlateLog Setup') }
        return
    }
    if ($action -notin 'Install','Resume') {
        $arguments = switch ($action) {
            'Repair' { '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}"' -f $repair }
            'Uninstall' { '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}" -Elevated' -f $uninstall }
        }
        if ($arguments) { Start-Process -FilePath $powershell -ArgumentList $arguments -WindowStyle Normal }
        return
    }
}

$form = [Windows.Forms.Form]::new()
$form.Text = if ($Preview) { 'PlateLog Setup - Preview' } else { 'PlateLog Setup' }
$form.StartPosition = 'CenterScreen'
$form.ClientSize = [Drawing.Size]::new(752,648)
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.AutoScaleMode = 'Dpi'
$form.AutoScroll = $true
$form.Font = [Drawing.Font]::new('Segoe UI',10)
$form.BackColor = [Drawing.Color]::White

$help = [Windows.Forms.ToolTip]::new()
$help.InitialDelay = 350
$help.ReshowDelay = 100
$help.AutoPopDelay = 16000
$help.ShowAlways = $true

function Set-WizardHelp([Windows.Forms.Control[]]$Controls, [string[]]$Lines) {
    foreach ($control in $Controls) {
        $help.SetToolTip($control, ($Lines -join [Environment]::NewLine))
        $control.AccessibleDescription = $Lines -join ' '
    }
}

function Add-Label([string]$Text, [int]$X, [int]$Y, [int]$Size = 10, [switch]$Bold) {
    $control = [Windows.Forms.Label]::new()
    $control.Text = $Text
    $control.Location = [Drawing.Point]::new($X,$Y)
    $control.AutoSize = $true
    if ($Size -ne 10 -or $Bold) {
        $style = if ($Bold) { [Drawing.FontStyle]::Bold } else { [Drawing.FontStyle]::Regular }
        $control.Font = [Drawing.Font]::new('Segoe UI',$Size,$style)
    }
    $form.Controls.Add($control)
    return $control
}

function Add-TextBox([string]$Text, [int]$X, [int]$Y, [int]$Width, [string]$Name) {
    $control = [Windows.Forms.TextBox]::new()
    $control.Text = $Text
    $control.AccessibleName = $Name
    $control.Location = [Drawing.Point]::new($X,$Y)
    $control.Size = [Drawing.Size]::new($Width,27)
    $form.Controls.Add($control)
    return $control
}

function Add-Button([string]$Text, [int]$X, [int]$Y, [int]$Width) {
    $control = [Windows.Forms.Button]::new()
    $control.Text = $Text
    $control.Location = [Drawing.Point]::new($X,$Y)
    $control.Size = [Drawing.Size]::new($Width,31)
    $form.Controls.Add($control)
    return $control
}

function Add-CertificateInput([string]$Label, [int]$Y) {
    $description = Add-Label $Label 23 ($Y+4)
    $box = Add-TextBox '' 210 $Y 420 $Label
    $browse = Add-Button 'Browse...' 640 ($Y-2) 89
    $browse.AccessibleName = "Browse for $Label"
    $browse.Tag = $box
    $browse.Add_Click({
        param($sender)
        $picker = [Windows.Forms.OpenFileDialog]::new()
        try {
            $picker.Filter = 'PEM files (*.pem)|*.pem|All files (*.*)|*.*'
            $picker.CheckFileExists = $true
            if ($picker.ShowDialog($form) -eq [Windows.Forms.DialogResult]::OK) {
                $sender.Tag.Text = $picker.FileName
            }
        } finally { $picker.Dispose() }
    })
    [pscustomobject]@{ Box=$box; Controls=@($description,$box,$browse) }
}

$heading = Add-Label 'Install PlateLog' 22 18 23 -Bold
$intro = if ($Preview) { 'Preview only. Hover over a setting or press F1 for help.' } else { 'PowerShell shows live output. Hover over a setting or press F1 for help.' }
$introLabel = Add-Label $intro 23 60
Set-WizardHelp @($heading,$introLabel) @(
    'Fresh Windows Server installation from the approved offline handover.',
    'Keep the installer ZIP, checksum file and Python installer beside the wizard.'
)

$networkName = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
$siteName = $networkName.HostName.ToLowerInvariant()
if ($networkName.DomainName) { $siteName += '.' + $networkName.DomainName.ToLowerInvariant() }
if ($siteName -notmatch '^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$') { $siteName = '' }
$siteLabel = Add-Label 'Server address' 23 105
$site = Add-TextBox $siteName 210 101 519 'Server address'
Set-WizardHelp @($siteLabel,$site) @(
    'Enter the full DNS name or IPv4 address staff will use for HTTPS.',
    'The TLS certificate must match it in the Subject Alternative Name (SAN).',
    'Enter the name or address by itself.'
)
$dataDefault = Join-Path $env:ProgramData 'PlateLog\data'
$dDrive = [IO.DriveInfo]::new('D:\')
if ($dDrive.IsReady -and $dDrive.DriveType -eq [IO.DriveType]::Fixed -and $dDrive.DriveFormat -eq 'NTFS') {
    $dataDefault = 'D:\PlateLog\data'
}
$dataLabel = Add-Label 'Data directory' 23 145
$dataPath = Add-TextBox $dataDefault 210 141 519 'Data directory'
Set-WizardHelp @($dataLabel,$dataPath) @(
    'Choose a new directory on a fixed local NTFS drive.',
    'Setup creates it for the PlateLog database, vehicle photos and application data.'
)

$modeLabel = Add-Label 'TLS certificate' 23 185
$managedOption = [Windows.Forms.RadioButton]::new()
$managedOption.Text = 'IT-managed certificate'
$managedOption.Location = [Drawing.Point]::new(210,182)
$managedOption.AutoSize = $true
$managedOption.Checked = $true
$selfSignedOption = [Windows.Forms.RadioButton]::new()
$selfSignedOption.Text = 'PlateLog-generated self-signed certificate'
$selfSignedOption.Location = [Drawing.Point]::new(420,182)
$selfSignedOption.AutoSize = $true
$form.Controls.AddRange(@($managedOption,$selfSignedOption))
Set-WizardHelp @($modeLabel) @(
    'Choose the server certificate used to establish its identity over HTTPS.'
)
Set-WizardHelp @($managedOption) @(
    'Preferred for work deployments. Use the certificate chain and key supplied by IT.',
    'Workstations can use the organisation''s approved CA trust.'
)
Set-WizardHelp @($selfSignedOption) @(
    'PlateLog issues its own server certificate for an isolated trial or IT-approved use.',
    'Workstations must explicitly trust the public certificate before using HTTPS.'
)

$chain = Add-CertificateInput 'Certificate chain (PEM)' 220
$key = Add-CertificateInput 'Private key (PEM)' 256
$trust = Add-CertificateInput 'CA trust bundle (optional)' 292
Set-WizardHelp $chain.Controls @(
    'Select the PEM file containing the server certificate first,',
    'followed by any intermediate CA certificates.'
)
Set-WizardHelp $key.Controls @(
    'Select the matching unencrypted PEM private key in its permanent, protected location.',
    'Grant read access to the Windows Local Service account for PlateLog startup.'
)
Set-WizardHelp $trust.Controls @(
    'Optional PEM file containing the CA certificates trusted for this server check.',
    'Leave blank to use Windows trust. Workstations manage their own certificate trust.'
)
$daysLabel = Add-Label 'Certificate validity (days)' 23 224
$days = [Windows.Forms.NumericUpDown]::new()
$days.AccessibleName = 'Certificate validity in days'
$days.Location = [Drawing.Point]::new(210,220)
$days.Size = [Drawing.Size]::new(112,27)
$days.Minimum = 1; $days.Maximum = 730; $days.Value = 365
$form.Controls.Add($days)
$certHint = Add-Label 'The wizard will show the public certificate path after setup.' 210 260
Set-WizardHelp @($daysLabel,$days) @(
    'Lifetime of the self-signed certificate, from 1 to 730 days. The default is 365.',
    'Plan renewal and redistribution of the replacement public certificate.'
)
Set-WizardHelp @($certHint) @(
    'Setup provides a public certificate (.cer) and a SHA-256 checksum for workstation trust.'
)

$passLabel = Add-Label 'Admin passphrase' 23 337
$pass = Add-TextBox '' 210 333 519 'PlateLog administrator passphrase'
$pass.UseSystemPasswordChar = $true
$confirmLabel = Add-Label 'Confirm passphrase' 23 375
$confirm = Add-TextBox '' 210 371 519 'Confirm Admin passphrase'
$confirm.UseSystemPasswordChar = $true
Set-WizardHelp @($passLabel,$pass) @(
    'Set a unique PlateLog admin passphrase of 15 or more characters.',
    'This installer accepts 14 or more characters.'
)
Set-WizardHelp @($confirmLabel,$confirm) @(
    'Re-enter the same PlateLog admin passphrase to check for typing errors.'
)

function Update-CertificateFields {
    $managed = $managedOption.Checked
    foreach ($inputControl in @($chain.Controls + $key.Controls + $trust.Controls)) { $inputControl.Visible = $managed }
    $daysLabel.Visible = !$managed; $days.Visible = !$managed; $certHint.Visible = !$managed
}
$managedOption.Add_CheckedChanged({ Update-CertificateFields })
Update-CertificateFields

$firewallLabel = Add-Label 'Windows Firewall' 23 414 10 -Bold
Set-WizardHelp @($firewallLabel) @('Optional inbound rules scoped to approved source addresses. Leave both options off if IT manages firewall policy.')
$staffFirewall = [Windows.Forms.CheckBox]::new()
$staffFirewall.Text = 'Allow staff HTTPS (443)'
$staffFirewall.Location = [Drawing.Point]::new(23,445)
$staffFirewall.AutoSize = $true
function Add-FirewallScope([int]$Top, [string]$Name) {
    $scope = [Windows.Forms.ComboBox]::new()
    $scope.Location = [Drawing.Point]::new(300,$Top)
    $scope.Width = 429
    $scope.AccessibleName = $Name
    [void]$scope.Items.Add('Any')
    $form.Controls.Add($scope)
    return $scope
}
$staffScope = Add-FirewallScope 442 'Staff source addresses or Any'
$cameraFirewall = [Windows.Forms.CheckBox]::new()
$cameraFirewall.Text = 'Enable camera HTTPS (8766)'
$cameraFirewall.Location = [Drawing.Point]::new(23,483)
$cameraFirewall.AutoSize = $true
$cameraScope = Add-FirewallScope 480 'Camera source addresses or Any'
$form.Controls.AddRange(@($staffFirewall,$cameraFirewall))
Set-WizardHelp @($staffFirewall,$staffScope) @(
    'Create an inbound rule for staff and Admin HTTPS on TCP 443.',
    'Enter source IPs or subnets approved by IT, separated by commas. Example: 192.0.2.0/24.',
    'Select Any to allow every reachable source on every firewall profile.'
)
Set-WizardHelp @($cameraFirewall,$cameraScope) @(
    'Start the dedicated HTTPS camera listener and allow TCP 8766 from approved sources.',
    'Enter camera or commissioning PC IPs separated by commas. Example: 192.0.2.15, 192.0.2.16.',
    'Select Any to allow every reachable source.',
    'Download Tester requires this listener and the commissioning setting in Admin.'
)
function Update-FirewallFields {
    $staffScope.Enabled = $staffFirewall.Checked
    $cameraScope.Enabled = $cameraFirewall.Checked
}
$staffFirewall.Add_CheckedChanged({ Update-FirewallFields })
$cameraFirewall.Add_CheckedChanged({ Update-FirewallFields })
Update-FirewallFields

$bar = [Windows.Forms.ProgressBar]::new()
$bar.AccessibleName = 'Installation progress'
$bar.Location = [Drawing.Point]::new(22,532)
$bar.Size = [Drawing.Size]::new(707,15)
$bar.Maximum = 6
$form.Controls.Add($bar)
$status = Add-Label 'Choose settings, then select Install.' 22 556 9
$status.AutoSize = $false
$status.Size = [Drawing.Size]::new(708,34)
$install = Add-Button 'Install' 620 601 109
$logButton = Add-Button 'Open setup log' 22 601 132
$certButton = Add-Button 'Certificate folder' 164 601 146
$logButton.Enabled = $false
$certButton.Visible = $false
$form.AcceptButton = $install
$install.Enabled = !$Preview
Set-WizardHelp @($bar,$status) @(
    'Shows the current phase and counts the completed steps.',
    'The PowerShell window shows the detailed output for each step.'
)
Set-WizardHelp @($install) @(
    'Check the media hashes, install Python if needed and install PlateLog.',
    'Setup registers a Windows scheduled task under Local Service and checks local HTTPS.'
)
Set-WizardHelp @($logButton) @(
    'Open the saved PowerShell setup transcript to review the checks or troubleshoot an error.'
)
Set-WizardHelp @($certButton) @(
    'Open the folder with the public .cer certificate and its SHA-256 checksum.',
    'Use these files for approved workstation trust. Keep the private key on the server.'
)
$form.Add_HelpRequested({
    param($sender,$eventArgs)
    $focused = $form.ActiveControl
    if ($focused) {
        $message = $help.GetToolTip($focused)
        if ($message) {
            $help.Show($message,$focused,0,$focused.Height+3,10000)
            $eventArgs.Handled = $true
        }
    }
})

$state = @{ Process=$null; Directory=$null; Log=$null; Status=$null; Request=$null; Certificate=$null }
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 400
$inputs = @($site,$dataPath,$managedOption,$selfSignedOption,$days,$pass,$confirm,$staffFirewall,$staffScope,$cameraFirewall,$cameraScope) + $chain.Controls + $key.Controls + $trust.Controls
function Get-SetupStatus {
    if (Test-Path -LiteralPath $state.Status -PathType Leaf) {
        try { return (Get-Content -LiteralPath $state.Status -Raw -ErrorAction Stop | ConvertFrom-Json) } catch {}
    }
}
$timer.Add_Tick({
    if (!$state.Process) { return }
    $result = Get-SetupStatus
    if ($state.Process.HasExited) { $result = Get-SetupStatus }
    if ($result) {
        $bar.Value = if ($result.Result -eq 'Complete') { $bar.Maximum } else { [Math]::Max(0,[int]$result.Step-1) }
        $status.Text = $result.Message
        if ($result.Result -eq 'Complete') {
            $status.Text = "Local HTTPS verified. PlateLog URL $($result.Details.Url)"
            $status.ForeColor = [Drawing.Color]::DarkGreen
            if ($result.Details.NetworkWarnings.Count) {
                $status.Text = "PlateLog is ready at $($result.Details.Url). Check the setup log for network warnings."
                $status.ForeColor = [Drawing.Color]::DarkOrange
            }
            if ($result.Details.PublicCertificate) {
                $state.Certificate = Split-Path -Parent $result.Details.PublicCertificate
                $certButton.Visible = $true
            }
        }
        if ($result.Result -eq 'Failed') { $status.ForeColor = [Drawing.Color]::Firebrick }
    }
    $logButton.Enabled = Test-Path -LiteralPath $state.Log -PathType Leaf
    if ($state.Process.HasExited) {
        $timer.Stop()
        if (!$result -or $result.Result -eq 'Running') {
            $status.Text = 'Setup stopped before it reported a result. Check the PowerShell window or setup log.'
            $status.ForeColor = [Drawing.Color]::Firebrick
        }
        if (Test-Path -LiteralPath $state.Request -PathType Leaf) {
            Remove-Item -LiteralPath $state.Request -Force -ErrorAction SilentlyContinue
        }
        $state.Process.Dispose()
        $state.Process = $null
        if ($result -and $result.Result -eq 'Failed' -and [int]$result.Step -le 1) {
            foreach ($control in $inputs) { $control.Enabled = $true }
            Update-FirewallFields
            $install.Text = if ($resumeStaged) { 'Resume setup' } else { 'Install' }
            $install.Tag = $null
        } else {
            $install.Text = 'Close'
            $install.Tag = 'Close'
            Set-WizardHelp @($install) @('Close the wizard after reviewing the final setup result.')
        }
        $install.Enabled = $true
    }
})
$logButton.Add_Click({
    if ($state.Log) {
        Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\notepad.exe') -ArgumentList ('"' + $state.Log + '"') -WindowStyle Normal
    }
})
$certButton.Add_Click({
    if ($state.Certificate) {
        Start-Process -FilePath (Join-Path $env:SystemRoot 'explorer.exe') -ArgumentList ('"' + $state.Certificate + '"') -WindowStyle Normal
    }
})
$install.Add_Click({
    if ($Preview) { return }
    if ($install.Tag -eq 'Close') { $form.Close(); return }

    $secured = $null
    try {
        if (!$site.Text.Trim() -or !$dataPath.Text.Trim()) { throw 'Enter the server DNS name and a new data folder.' }
        if ($pass.Text.Length -lt 14 -or [Text.Encoding]::UTF8.GetByteCount($pass.Text) -gt 1024) {
            throw 'Use an Admin passphrase of 14 or more characters and at most 1,024 UTF-8 bytes.'
        }
        if ($pass.Text -cne $confirm.Text) { throw 'The Admin passphrases do not match.' }
        if ($managedOption.Checked -and (!$chain.Box.Text.Trim() -or !$key.Box.Text.Trim())) {
            throw 'Choose the IT certificate chain and matching private key files.'
        }
        $staffAddresses = @()
        $cameraAddresses = @()
        if ($staffFirewall.Checked) { $staffAddresses = @(ConvertTo-PlateLogFirewallScope $staffScope.Text) }
        if ($cameraFirewall.Checked) { $cameraAddresses = @(ConvertTo-PlateLogFirewallScope $cameraScope.Text) }
        # The request is created inside the current Windows user's profile. The
        # passphrase is exported as a DPAPI-protected SecureString and removed
        # by the same Windows user in the worker process.
        $secured = ConvertTo-SecureString $pass.Text -AsPlainText -Force
        $inputValues = @{
            SiteName=$site.Text.Trim().TrimEnd('.').ToLowerInvariant()
            DataDirectory=$dataPath.Text.Trim()
            CertificateMode=$(if ($managedOption.Checked) { 'ITManaged' } else { 'PlateLogGenerated' })
            CertificateDays=[int]$days.Value
            CertificatePath=$chain.Box.Text.Trim(); PrivateKeyPath=$key.Box.Text.Trim()
            TrustBundlePath=$trust.Box.Text.Trim(); AdminPassword=$secured
            StaffFirewallAddresses=$staffAddresses; CameraFirewallAddresses=$cameraAddresses
        }
        $localApp = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
        $state.Directory = Join-Path $localApp ('PlateLog Setup\' + [guid]::NewGuid().ToString('n'))
        $null = New-Item -ItemType Directory -Path $state.Directory -Force
        $state.Request = Join-Path $state.Directory 'request.clixml'
        $state.Status = Join-Path $state.Directory 'status.json'
        $state.Log = Join-Path $state.Directory 'Setup.log'
        $inputValues | Export-Clixml -LiteralPath $state.Request
        $inputValues.AdminPassword = $null
        $args = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -RequestPath "{1}"' -f $worker,$state.Request
        if ($resumeStaged) { $args += ' -Resume' }
        $state.Process = Start-Process -FilePath $powershell -ArgumentList $args -WindowStyle Normal -PassThru
        $pass.Clear(); $confirm.Clear()
        foreach ($control in $inputs) { $control.Enabled = $false }
        $install.Enabled = $false
        $status.ForeColor = [Drawing.Color]::Black
        $status.Text = 'Starting the installation console...'
        $timer.Start()
    } catch {
        if (!$state.Process -and $state.Request -and (Test-Path -LiteralPath $state.Request)) {
            Remove-Item -LiteralPath $state.Request -Force -ErrorAction SilentlyContinue
        }
        $status.ForeColor = [Drawing.Color]::Firebrick
        $status.Text = $_.Exception.Message
    } finally { if ($secured) { $secured.Dispose() } }
})
$form.Add_FormClosing({
    param($sender,$eventArgs)
    if ($state.Process -and !$state.Process.HasExited) {
        $eventArgs.Cancel = $true
        $status.Text = 'Setup is still running. Follow the progress in the PowerShell window.'
    }
})
$form.Add_Load({
    if ($resumeStaged) {
        $site.Text = $resumeStaged.SiteName
        $dataPath.Text = $resumeStaged.DataDirectory
        $dataPath.ReadOnly = $true
        $managedOption.Checked = $resumeStaged.CertificateMode -eq 'ITManaged'
        $selfSignedOption.Checked = !$managedOption.Checked
        $staffFirewall.Checked = [bool]@($resumeStaged.StaffFirewallAddresses | Where-Object { $_ }).Count
        $cameraFirewall.Checked = [bool]@($resumeStaged.CameraFirewallAddresses | Where-Object { $_ }).Count
        if ($staffFirewall.Checked) { $staffScope.Text = $resumeStaged.StaffFirewallAddresses -join ', ' }
        if ($cameraFirewall.Checked) { $cameraScope.Text = $resumeStaged.CameraFirewallAddresses -join ', ' }
        Update-FirewallFields
        $status.Text = 'Confirm your setup details and re-enter the Admin passphrase.'
        $install.Text = 'Resume setup'
    }
    $workArea = [Windows.Forms.Screen]::FromControl($form).WorkingArea
    if ($form.Height -gt $workArea.Height) { $form.Height = $workArea.Height }
    if ($form.Width -gt $workArea.Width) { $form.Width = $workArea.Width }
})
try { [void]$form.ShowDialog() } finally { $timer.Dispose(); $help.Dispose(); $form.Dispose() }
