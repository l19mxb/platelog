param([string]$Source,[string]$Root)
$ErrorActionPreference='Stop'
$global:CurrentTask=$null;$global:ServiceExists=$false;$global:Registrations=0;$global:VerifyCalls=0;$global:Updates=0
function Get-ScheduledTask { param($TaskName,$TaskPath,$ErrorAction) return $global:CurrentTask }
function Get-Service { param($Name,$ErrorAction) if($global:ServiceExists){return [pscustomobject]@{Name='PlateLog'}} }
function New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory) [pscustomobject]@{Execute=$Execute;Arguments=$Argument;WorkingDirectory=$WorkingDirectory} }
function New-ScheduledTaskTrigger { param([switch]$AtStartup) [pscustomobject]@{AtStartup=[bool]$AtStartup} }
function New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) [pscustomobject]@{UserId=$UserId;LogonType=$LogonType;RunLevel=$RunLevel} }
function New-ScheduledTaskSettingsSet { param($MultipleInstances,$ExecutionTimeLimit,$RestartCount,$RestartInterval,[switch]$StartWhenAvailable,[switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries) [pscustomobject]@{MultipleInstances=$MultipleInstances;ExecutionTimeLimit=$ExecutionTimeLimit;RestartCount=$RestartCount;RestartInterval=$RestartInterval} }
function Register-ScheduledTask { param($TaskName,$TaskPath,$Action,$Trigger,$Principal,$Settings,$Description,$ErrorAction) $global:Registrations++;$global:CurrentTask=[pscustomobject]@{Actions=@($Action);Triggers=@($Trigger);Principal=$Principal;Settings=$Settings;Description=$Description;State='Ready'} }
function Set-ScheduledTask { param($InputObject,$ErrorAction) $global:Updates++;$global:CurrentTask=$InputObject }
$package=Join-Path $Root 'package';$configuration=Join-Path $Root 'configuration'
New-Item -ItemType Directory -Path $package,$configuration,(Join-Path $package 'setup')|Out-Null
$helperRoot=if(Test-Path -LiteralPath (Join-Path $Source 'CertificateSetup.ps1')){$Source}else{Join-Path $Source 'setup'}
Copy-Item -LiteralPath (Join-Path $helperRoot 'CertificateSetup.ps1') -Destination (Join-Path $package 'setup/CertificateSetup.ps1')
$installer=(Get-Content -LiteralPath (Join-Path $Source 'Install-PlateLogTask.ps1') -Raw).Replace('#Requires -RunAsAdministrator','')
[IO.File]::WriteAllText((Join-Path $package 'Install-PlateLogTask.ps1'),$installer)
$stub='param([string]$SettingsPath,[switch]$VerifyOnly,[switch]$ResumeAfterRecovery,[switch]$EnableCamera);$global:VerifyCalls++;[pscustomobject]@{Result="Verified";Started=$false}'
[IO.File]::WriteAllText((Join-Path $package 'Start-PlateLog.ps1'),$stub)
$path=Join-Path $configuration 'installation.json'
function Config([string]$Package,[string]$Sid='S-1-5-19') {[IO.File]::WriteAllText($path,(@{SchemaVersion=1;PackageDirectory=$Package;RuntimeSid=$Sid}|ConvertTo-Json))}
function Need($Condition,[string]$Message){if(!$Condition){throw $Message}}
function Reject([scriptblock]$Action,[string]$Message){$failed=$false;try{& $Action|Out-Null}catch{$failed=$true};Need $failed $Message}
Config $package
& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path|Out-Null
Need ($global:Registrations-eq1-and$global:VerifyCalls-eq1) 'Expected exactly one explicit registration and validation'
Need ($global:CurrentTask.Principal.UserId-eq'S-1-5-19'-and$global:CurrentTask.Principal.LogonType-eq'ServiceAccount') 'Task identity differs'
Need ($global:CurrentTask.Settings.RestartCount-eq3-and$global:CurrentTask.Settings.RestartInterval.TotalSeconds-eq60-and$global:CurrentTask.Settings.ExecutionTimeLimit.TotalSeconds-eq0) 'Restart policy differs'
Need ($global:CurrentTask.Settings.MultipleInstances-eq'IgnoreNew'-and$global:CurrentTask.Triggers[0].AtStartup) 'Startup/duplicate policy differs'
Need ($global:CurrentTask.Actions[0].Arguments.StartsWith('-NoProfile -NonInteractive')) 'Interactive flags present'
Need ($global:CurrentTask.Actions[0].Arguments-notmatch'AdminPassword|UseInitialAdmin|AutoSend') 'Unexpected secret or commissioning flags'
$approvedTask=$global:CurrentTask
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path} 'Existing task replaced'
Need ($global:Registrations-eq1-and$global:VerifyCalls-eq1) 'Existing task was mutated'
$global:CurrentTask=$null;$global:ServiceExists=$true
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path} 'Existing service not rejected'
Need ($global:Registrations-eq1) 'Existing service caused registration'
$global:ServiceExists=$false
Config $Root
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path} 'Wrong package accepted'
Config $package ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path} 'Non-LocalService helper identity accepted'
Config $package
[IO.File]::WriteAllText((Join-Path $package 'Start-PlateLog.ps1'),'param([string]$SettingsPath,[switch]$VerifyOnly,[switch]$ResumeAfterRecovery,[switch]$EnableCamera);[pscustomobject]@{Result="Failed"}')
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path} 'Failed validation accepted'
Need ($global:Registrations-eq1) 'Failed validation caused registration'
[IO.File]::WriteAllText((Join-Path $package 'Start-PlateLog.ps1'),$stub)
$global:CurrentTask=$approvedTask
& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path -UpdateExisting -ResumeAfterRecovery -EnableCamera|Out-Null
Need ($global:Updates-eq1-and$global:Registrations-eq1-and$global:CurrentTask.Actions[0].Arguments.EndsWith(' -EnableCamera -ResumeAfterRecovery')) 'Owned stopped recovery update differs'
$global:CurrentTask.State='Running'
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path -UpdateExisting} 'Running task was updated'
Need ($global:Updates-eq1) 'Running task was changed'
$global:CurrentTask.State='Ready';$global:CurrentTask.Description='unrelated'
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path -UpdateExisting} 'Unrelated task was updated'
Need ($global:Updates-eq1) 'Unrelated task was changed'
$global:CurrentTask=$null
Reject {& (Join-Path $package 'Install-PlateLogTask.ps1') -SettingsPath $path -UpdateExisting} 'Missing task update created a task'
Need ($global:Updates-eq1-and$global:Registrations-eq1) 'Missing task update changed state'
@{Result='Passed';Cases=11;RealTaskOrServiceActions=0;OnlyTemporaryFiles=$true}|ConvertTo-Json -Compress
