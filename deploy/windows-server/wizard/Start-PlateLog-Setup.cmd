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
    "    $names = @('Setup-PlateLog-Wizard.ps1', 'Install-PlateLogOffline.ps1', 'PlateLogFirewall.ps1', 'Repair-PlateLogOffline.ps1', 'Reset-PlateLogAdmin.ps1', 'Uninstall-PlateLog.ps1', 'Start-PlateLog-Setup.cmd', 'Uninstall PlateLog.cmd', 'PlateLog-Windows-Offline.zip');" ^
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
    "        $checksum = Join-Path $parent ($zipName + '.sha256');" ^
    "        if (!(Test-Path -LiteralPath $checksum -PathType Leaf)) {" ^
    "            $checksum = Select-SetupFile 'Choose the approved PlateLog Setup checksum from GitHub or IT' 'SHA-256 checksum (*.sha256)|*.sha256' $parent;" ^
    "        }" ^
    "        $source = Split-Path -Parent $checksum;" ^
    "        $zip = Join-Path $source $zipName;" ^
    "        if (!(Test-Path -LiteralPath $zip -PathType Leaf)) {" ^
    "            $zip = Select-SetupFile 'Choose the original PlateLog Setup ZIP' 'ZIP archive (*.zip)|*.zip' $source;" ^
    "        }" ^
    "        if ((Get-Item -LiteralPath $checksum).Length -gt 1024) { throw 'Select the approved PlateLog Setup checksum file.'; }" ^
    "        $match = [regex]::Match([IO.File]::ReadAllText($checksum).Trim(), '^([0-9a-fA-F]{64})[ \t]+\*?PlateLog-Setup-Wizard-v3\.zip$');" ^
    "        if (!$match.Success) { throw 'Select the approved checksum for PlateLog-Setup-Wizard-v3.zip.'; }" ^
    "        $prompt = 'Windows marked some setup files as downloaded. Use this separately approved checksum to verify the ZIP and open the wizard?' + [Environment]::NewLine + $checksum;" ^
    "        if ([Windows.Forms.MessageBox]::Show($prompt, 'Verify PlateLog Setup', 'YesNo', 'Question', 'Button2') -ne 'Yes') { exit 0; }" ^
    "        Add-Type -AssemblyName System.IO.Compression;" ^
    "        $stream = [IO.File]::Open($zip, 'Open', 'Read', 'Read');" ^
    "        try {" ^
    "            if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ine $match.Groups[1].Value) { throw 'The setup ZIP does not match the approved checksum. Download the ZIP and checksum from the same release.'; }" ^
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
