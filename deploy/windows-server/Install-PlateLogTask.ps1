#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$SettingsPath = (Join-Path $env:ProgramData 'PlateLog\config\installation.json'),
    [switch]$UpdateExisting,
    [switch]$EnableCamera,
    [switch]$ResumeAfterRecovery
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'setup\CertificateSetup.ps1')
$settingsPath = Get-PlateLogFullPath $SettingsPath
$settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
$package = (Get-PlateLogFullPath $PSScriptRoot).TrimEnd('\')
if ($settings.SchemaVersion -ne 1 -or (Get-PlateLogFullPath $settings.PackageDirectory).TrimEnd('\') -ine $package) {
    throw 'The installation settings do not belong to this package.'
}
if ((Get-PlateLogRuntimeSid $settings.RuntimeSid).Value -ne 'S-1-5-19') {
    throw 'This task helper supports Local Service. Use the approved IT supervisor for another runtime account.'
}
$name='PlateLog'
$launcher=Join-Path $package 'Start-PlateLog.ps1'
if ($launcher.Contains('"') -or $settingsPath.Contains('"')) { throw 'Task paths cannot contain quotes.' }
$executable=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$baseArguments='-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -SettingsPath "{1}"' -f $launcher,$settingsPath
$arguments=$baseArguments
if ($EnableCamera) { $arguments+=' -EnableCamera' }
if ($ResumeAfterRecovery) { $arguments+=' -ResumeAfterRecovery' }
$description='PlateLog Windows Server startup; settings='+$settingsPath
function Assert-OwnedTask($Task) {
    if ($Task.Description -cne $description -or (Get-PlateLogRuntimeSid $Task.Principal.UserId).Value -ne 'S-1-5-19' -or
        @($Task.Actions).Count -ne 1 -or $Task.Actions[0].Execute -ine $executable -or
        $Task.Actions[0].WorkingDirectory -ine $package -or
        $Task.Actions[0].Arguments -cnotin @($baseArguments,($baseArguments+' -EnableCamera'),($baseArguments+' -ResumeAfterRecovery'),($baseArguments+' -EnableCamera -ResumeAfterRecovery'))) {
        throw 'The existing task is not the exact PlateLog task for these paths and Local Service. Nothing was replaced.'
    }
}
$existing=Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing) {
    if (!$UpdateExisting) { throw 'The PlateLog task already exists. Stop and inspect it before explicitly using -UpdateExisting.' }
    Assert-OwnedTask $existing
    if ($existing.State -notin @('Ready','Disabled')) { throw 'Stop the owned PlateLog task before updating it. No process was stopped.' }
} elseif ($UpdateExisting) { throw 'There is no existing task to update. Omit -UpdateExisting for a fresh task.' }
if (Get-Service -Name $name -ErrorAction SilentlyContinue) { throw 'A PlateLog service already exists; do not run two supervisors.' }
$check=@{SettingsPath=$settingsPath;VerifyOnly=$true}
if ($EnableCamera) { $check.EnableCamera=$true }
if ($ResumeAfterRecovery) { $check.ResumeAfterRecovery=$true }
$verified=& $launcher @check
if (!$? -or @($verified | Where-Object {$_.PSObject.Properties['Result'] -and $_.Result -eq 'Verified'}).Count -ne 1) {
    throw 'The production launcher did not pass its read-only configuration check.'
}
$action=New-ScheduledTaskAction -Execute $executable -Argument $arguments -WorkingDirectory $package
$trigger=New-ScheduledTaskTrigger -AtStartup
$principal=New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
$options=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval ([TimeSpan]::FromMinutes(1)) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
if ($existing) {
    # Edit only the validated stopped task. Set-ScheduledTask has no process action.
    $existing.Actions=@($action);$existing.Triggers=@($trigger);$existing.Principal=$principal
    $existing.Settings=$options;$existing.Description=$description
    Set-ScheduledTask -InputObject $existing -ErrorAction Stop|Out-Null
} else {
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal `
        -Settings $options -Description $description -ErrorAction Stop|Out-Null
}
$task=Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop
Assert-OwnedTask $task
function Span-Seconds($Value) {
    if ($Value -is [TimeSpan]) { return $Value.TotalSeconds }
    return [Xml.XmlConvert]::ToTimeSpan([string]$Value).TotalSeconds
}
if ($task.Actions[0].Arguments -cne $arguments -or $task.Settings.MultipleInstances -notin @('IgnoreNew',2) -or
    $task.Settings.RestartCount -ne 3 -or (Span-Seconds $task.Settings.RestartInterval) -ne 60 -or
    (Span-Seconds $task.Settings.ExecutionTimeLimit) -ne 0) {
    throw 'The registered task differs from the requested definition. Inspect it; no task or process was removed.'
}
Write-Host 'PlateLog startup task configured. No process was started or stopped by this helper.'
Write-Host "Start with: Start-ScheduledTask -TaskName '$name'"
Write-Host "Check with: Get-ScheduledTaskInfo -TaskName '$name'"
[pscustomobject]@{Result=$(if($existing){'Updated'}else{'Registered'});TaskName=$name;RuntimeSid='S-1-5-19';Started=$false;
    SettingsPath=$settingsPath;StartupTrigger=$true;FailureRestarts=3;MultipleInstances='IgnoreNew';ResumeAfterRecovery=[bool]$ResumeAfterRecovery;EnableCamera=[bool]$EnableCamera}
