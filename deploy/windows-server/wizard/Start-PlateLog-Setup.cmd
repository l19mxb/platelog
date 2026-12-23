@echo off
setlocal DisableDelayedExpansion
set "PLATELOG_SETUP_ROOT=%~dp0"
set "PSModulePath="

rem Keep this preflight in the launcher so it can verify marked setup files before starting any script.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -STA -Command ^
    "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue';" ^
    "Add-Type -AssemblyName System.Windows.Forms;" ^
    "[Windows.Forms.Application]::EnableVisualStyles();" ^
    "function Select-SetupFile($title, $filter, $directory) {" ^
    "    $dialog = [Windows.Forms.OpenFileDialog]::new();" ^
    "    try {" ^
    "        $dialog.Title = $title; $dialog.Filter = $filter; $dialog.InitialDirectory = $directory;" ^
    "        if ($dialog.ShowDialog() -ne 'OK') { throw [OperationCanceledException]::new(); }" ^
    "        return $dialog.FileName;" ^
    "    } finally { $dialog.Dispose(); }" ^
    "}" ^
    "try {" ^
    "    $root = $env:PLATELOG_SETUP_ROOT;" ^
    "    $wizard = Join-Path $root 'Setup-PlateLog-Wizard.ps1';" ^
    "    $names = @('Setup-PlateLog-Wizard.ps1', 'Install-PlateLogOffline.ps1', 'PlateLogFirewall.ps1', 'PlateLogSetupRecovery.ps1', 'Repair-PlateLogOffline.ps1', 'Restore-PlateLog.ps1', 'Reset-PlateLogAdmin.ps1', 'Uninstall-PlateLog.ps1', 'Start-PlateLog-Setup.cmd', 'Uninstall PlateLog.cmd', 'PlateLog-Windows-Offline.zip');" ^
    "    $files = foreach ($name in $names) {" ^
    "        $path = Join-Path $root $name;" ^
    "        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Extract the whole PlateLog Setup ZIP into a local folder, then open Start-PlateLog-Setup.cmd again.'; }" ^
    "        $file = Get-Item -LiteralPath $path;" ^
    "        if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Extract fresh setup files directly to a local folder.'; }" ^
    "        $file;" ^
    "    }" ^
    "    $policy = Get-ExecutionPolicy;" ^
    "    if ($policy -eq 'Restricted' -and (Get-ExecutionPolicy -List | Where-Object ExecutionPolicy -eq Restricted)) {" ^
    "        throw 'Windows policy blocks PowerShell scripts on this computer. Ask IT for an approved way to run setup.';" ^
    "    }" ^
    "    if ($policy -eq 'AllSigned') {" ^
    "        foreach ($file in $files | Where-Object Extension -eq '.ps1') {" ^
    "            if ((Get-AuthenticodeSignature -LiteralPath $file.FullName).Status -ne 'Valid') {" ^
    "                throw 'Windows requires signed PowerShell scripts. Ask IT for a signed PlateLog setup package.';" ^
    "            }" ^
    "        }" ^
    "    }" ^
    "    $marked = @($files | Where-Object { $_.Extension -in '.ps1', '.zip' -and (Get-Item -LiteralPath $_.FullName -Stream Zone.Identifier -ErrorAction SilentlyContinue) });" ^
    "    if ($marked.Count -and $policy -ne 'AllSigned') {" ^
    "        $folder = Get-Item -LiteralPath $root;" ^
    "        if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Extract the ZIP directly to a new local folder before verifying setup.'; }" ^
    "        $parent = Split-Path -Parent $root.TrimEnd('\');" ^
    "        $zipName = 'PlateLog-Setup-Wizard-v3.zip';" ^
    "        $zip = Join-Path $parent ($folder.Name + '.zip');" ^
    "        if (!(Test-Path -LiteralPath $zip -PathType Leaf)) { $zip = Join-Path $parent $zipName; }" ^
    "        if (!(Test-Path -LiteralPath $zip -PathType Leaf)) {" ^
    "            $zip = Select-SetupFile 'Choose the original PlateLog Setup ZIP' 'ZIP archive (*.zip)|*.zip' $parent;" ^
    "        }" ^
    "        Add-Type -AssemblyName System.IO.Compression;" ^
    "        $prompt = 'Windows marked this download. Paste the approved SHA-256 from the PlateLog release page or IT, then choose OK to verify ' + [IO.Path]::GetFileName($zip) + ' and open setup.';" ^
    "        $approved = (& {" ^
    "            $form = [Windows.Forms.Form]@{Text='Verify PlateLog Setup';Width=580;Height=235;StartPosition='CenterScreen';FormBorderStyle='FixedDialog';MaximizeBox=$false;MinimizeBox=$false};" ^
    "            try {" ^
    "                $label = [Windows.Forms.Label]@{Text=$prompt;Left=16;Top=15;Width=530;Height=48};" ^
    "                $link = [Windows.Forms.LinkLabel]@{Text='View the published SHA-256';Left=16;Top=65;AutoSize=$true};" ^
    "                $link.Add_LinkClicked({Start-Process 'https://github.com/l19mxb/platelog/releases/tag/wizard-v3-firewall-renewal'});" ^
    "                $entry = [Windows.Forms.TextBox]@{Left=16;Top=95;Width=530;AccessibleName='Approved SHA-256'};" ^
    "                $ok = [Windows.Forms.Button]@{Text='OK';Left=376;Top=134;DialogResult='OK'};" ^
    "                $cancel = [Windows.Forms.Button]@{Text='Cancel';Left=467;Top=134;DialogResult='Cancel'};" ^
    "                $form.Controls.AddRange(@($label,$link,$entry,$ok,$cancel));" ^
    "                $form.AcceptButton=$ok; $form.CancelButton=$cancel; $form.ActiveControl=$entry;" ^
    "                if ($form.ShowDialog() -eq 'OK') { $entry.Text.Trim() }" ^
    "            } finally { $form.Dispose() }" ^
    "        });" ^
    "        if (!$approved) { exit 0; }" ^
    "        $match = [regex]::Match($approved, '\A(?:sha256:)?([0-9a-f]{64})\z', [Text.RegularExpressions.RegexOptions]::IgnoreCase);" ^
    "        if (!$match.Success) { throw 'Paste the 64-character SHA-256 shown on the release page or supplied by IT.'; }" ^
    "        $stream = [IO.File]::Open($zip, 'Open', 'Read', 'Read');" ^
    "        try {" ^
    "            if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ine $match.Groups[1].Value) { throw 'The setup ZIP does not match the approved SHA-256. Use the digest shown for this ZIP on its release page.'; }" ^
    "            $stream.Position = 0;" ^
    "            $archive = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read, $true);" ^
    "            try {" ^
    "                foreach ($file in $files) {" ^
    "                    $entries = @($archive.Entries | Where-Object FullName -ceq $file.Name);" ^
    "                    if ($entries.Count -ne 1) { throw ('The approved ZIP must contain exactly one copy of ' + $file.Name + '.'); }" ^
    "                    $entryStream = $entries[0].Open();" ^
    "                    try { $expected = (Get-FileHash -InputStream $entryStream -Algorithm SHA256).Hash; }" ^
    "                    finally { $entryStream.Dispose(); }" ^
    "                    if ((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash -cne $expected) { throw ('The extracted setup file ' + $file.Name + ' differs from the approved ZIP. Extract the ZIP into a new folder.'); }" ^
    "                }" ^
    "            } finally { $archive.Dispose(); }" ^
    "        } finally { $stream.Dispose(); }" ^
    "        foreach ($file in $marked) { Unblock-File -LiteralPath $file.FullName; }" ^
    "    }" ^
    "    $launchPolicy = if ($policy -eq 'AllSigned') { 'AllSigned' } else { 'RemoteSigned' };" ^
    "    $powershell = Join-Path $PSHOME 'powershell.exe';" ^
    "    & $powershell -NoProfile -STA -ExecutionPolicy $launchPolicy -File $wizard;" ^
    "    exit $LASTEXITCODE;" ^
    "} catch [OperationCanceledException] { exit 0; } catch {" ^
    "    [void][Windows.Forms.MessageBox]::Show($_.Exception.Message, 'PlateLog Setup', 'OK', 'Error'); exit 1;" ^
    "}"
set "PLATELOG_SETUP_EXIT=%ERRORLEVEL%"
if not "%PLATELOG_SETUP_EXIT%"=="0" pause
exit /b %PLATELOG_SETUP_EXIT%
