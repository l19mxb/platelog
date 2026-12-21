#Requires -Version 5.1
param([string]$ScratchParent = [IO.Path]::GetTempPath())
$ErrorActionPreference = 'Stop'
$path = Join-Path $PSScriptRoot '..\deploy\windows-server\wizard\Uninstall-PlateLog.ps1'
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
if ($errors) { throw ($errors | Out-String) }
# Load only function definitions. The launcher, elevation and production paths never run in the fixture.
foreach ($definition in $ast.EndBlock.Statements | Where-Object { $_ -is [Management.Automation.Language.FunctionDefinitionAst] }) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$root = [IO.Directory]::CreateDirectory((Join-Path $ScratchParent ('PlateLog-Uninstall-Cases-' + [guid]::NewGuid().ToString('N')))).FullName
$sid = [Security.Principal.SecurityIdentifier]::new('S-1-5-19')
$passed = 0

function Assert-Case([bool]$Condition, [string]$Message) {
    if (!$Condition) { throw $Message }
}
function Assert-Blocked([scriptblock]$Action, [string]$Message) {
    try { & $Action } catch {
        if ($_.Exception.Message -like "*$Message*") { return }
        throw
    }
    throw "Expected refusal: $Message"
}
function New-Folder([string]$Path) { [IO.Directory]::CreateDirectory($Path).FullName }
function Copy-Record([string]$Path, $Value) {
    [IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
}
function New-Case([string]$Name) {
    $directory = New-Folder (Join-Path $root $Name)
    $script:program = New-Folder (Join-Path $directory 'Program Files')
    $script:programData = New-Folder (Join-Path $directory 'ProgramData')
    $script:package = New-Folder (Join-Path $program 'PlateLog\server')
    $script:media = New-Folder (Join-Path $program 'PlateLog\media')
    $script:runtime = New-Folder (Join-Path $program 'PlateLog\python')
    $script:config = New-Folder (Join-Path $programData 'PlateLog\config')
    $script:dataPath = New-Folder (Join-Path $directory ('V' + [char]0xE9 + 'hicules'))
    $script:separate = New-Folder (Join-Path $directory 'Backups')
    [IO.File]::WriteAllText((Join-Path $dataPath 'platelog.sqlite3'), 'fixture')
    [IO.File]::WriteAllText((Join-Path $separate 'retained.zip'), 'fixture')
    [IO.File]::WriteAllText((Join-Path $runtime 'python.exe'), 'fixture')
    [IO.File]::WriteAllText((Join-Path $package 'app.txt'), 'fixture')
    [IO.File]::WriteAllText((Join-Path $media 'package.zip'), 'fixture')
    $script:settings = @{ SchemaVersion = 1; RuntimeSid = 'S-1-5-19'; PackageDirectory = $package
        ConfigurationDirectory = $config; DataDirectory = $dataPath }
    $script:settingsPath = Join-Path $config 'installation.json'
    Copy-Record $settingsPath $settings
    Copy-Record (Join-Path $config 'certificate-setup.json') @{ Owner = 'PlateLog certificate setup'; SchemaVersion = 1 }
    $script:task = [pscustomobject]@{ Description = "PlateLog Windows Server startup; settings=$settingsPath"
        State = 'Running'; Principal = @{ UserId = 'S-1-5-19'; LogonType = 'ServiceAccount'; RunLevel = 'Limited' }
        Actions = @(@{ Execute = (Join-Path $PSHOME 'powershell.exe'); WorkingDirectory = $package
            Arguments = ('-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "{0}" -SettingsPath "{1}" -EnableCamera' -f (Join-Path $package 'Start-PlateLog.ps1'), $settingsPath) }) }
    $script:firewall = [pscustomobject]@{ Name = 'PlateLog-Staff-HTTPS'; DisplayName = 'PlateLog staff HTTPS'
        Group = 'PlateLog'; Direction = 'Inbound'; Action = 'Allow'; Profile = 'Any'; EdgeTraversalPolicy = 'Block' }
    $script:port = '443'
    $script:ownedActions = [Collections.Generic.List[string]]::new()
    $script:choices = [Collections.Generic.Queue[string]]::new()
    $script:linkedFolder = $null
}
# All host-wide operations are replaced by fixture functions, including the process check.
function Get-Acl {
    param([string]$LiteralPath)
    $security = [Security.AccessControl.DirectorySecurity]::new()
    if ($LiteralPath -in $script:dataPath, $script:config, $script:package) {
        $security.SetAccessRuleProtection($true, $false)
        $rights = if ($LiteralPath -eq $script:dataPath) { 'Modify' } else { 'ReadAndExecute' }
        $security.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, $rights, 'Allow'))
    }
    $security
}
function Get-Service { }
function Get-ScheduledTask { $script:task }
function Disable-ScheduledTask { param($InputObject) $script:ownedActions.Add('disable') }
function Stop-ScheduledTask { param($InputObject) $script:ownedActions.Add('stop'); $InputObject.State = 'Disabled' }
function Unregister-ScheduledTask {
    [CmdletBinding(SupportsShouldProcess)]
    param($InputObject)
    $script:ownedActions.Add('unregister')
    $script:task = $null
}
function Get-CimInstance { }
function Get-NetFirewallRule { $script:firewall }
function Get-NetFirewallPortFilter { process { [pscustomobject]@{ Protocol = 'TCP'; LocalPort = @($script:port) } } }
function Remove-NetFirewallRule { param($InputObject) $script:ownedActions.Add('firewall'); $script:firewall = $null }
function Read-Host { param($Prompt) if ($script:choices.Count) { $script:choices.Dequeue() } else { '' } }
function Get-ChildItem {
    [CmdletBinding()]
    param([string]$LiteralPath, [switch]$Force, [switch]$File, [string]$Filter)
    Microsoft.PowerShell.Management\Get-ChildItem @PSBoundParameters
    if ($script:linkedFolder -and $LiteralPath -eq $script:linkedFolder) {
        [pscustomobject]@{ Attributes = [IO.FileAttributes]::ReparsePoint; FullName = (Join-Path $LiteralPath 'junction') }
    }
}
function Invoke-Case([string[]]$Responses) {
    foreach ($response in $Responses) { $script:choices.Enqueue($response) }
    Invoke-PlateLogUninstall $program $programData
}
function Assert-NoRemoval {
    Assert-Case ((Test-Path -LiteralPath $package) -and (Test-Path -LiteralPath $dataPath) -and
        ($ownedActions.Count -eq 0)) 'No task, firewall, application or data changes were expected.'
}

New-Case 'cancel'
Invoke-Case @('')
Assert-NoRemoval
Assert-Case (!(Test-Path -LiteralPath (Join-Path $config 'update.lock'))) 'Cancellation created an update lock.'
$passed++
New-Case 'incorrect-confirmation'
Invoke-Case @('2','delete platelog data')
Assert-NoRemoval
$passed++
New-Case 'keep'
Invoke-Case @('1','REMOVE PLATELOG')
Assert-Case (!(Test-Path -LiteralPath $package) -and !(Test-Path -LiteralPath $media) -and
    (Test-Path -LiteralPath $settingsPath) -and (Test-Path -LiteralPath (Join-Path $dataPath 'platelog.sqlite3')) -and
    (Test-Path -LiteralPath (Join-Path $runtime 'python.exe')) -and (Test-Path -LiteralPath (Join-Path $separate 'retained.zip')) -and
    ($ownedActions -join ',' -eq 'disable,stop,firewall,unregister')) 'Keep did not preserve the expected files or task sequence.'
$passed++
Invoke-Case @('2','DELETE PLATELOG DATA')
Assert-Case (!(Test-Path -LiteralPath $config) -and !(Test-Path -LiteralPath $dataPath) -and
    (Test-Path -LiteralPath $runtime) -and (Test-Path -LiteralPath $separate)) 'Wipe after keep failed.'
$passed++
New-Case 'full-wipe'
Invoke-Case @('2','DELETE PLATELOG DATA')
Assert-Case (!(Test-Path -LiteralPath $dataPath) -and !(Test-Path -LiteralPath $config) -and
    !(Test-Path -LiteralPath $package) -and !(Test-Path -LiteralPath $media) -and
    (Test-Path -LiteralPath $runtime) -and (Test-Path -LiteralPath $separate)) 'Full wipe did not match displayed paths.'
$passed++
New-Case 'foreign-task'
$task.Actions[0].Arguments = '-File C:\Unrelated.ps1'
Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'startup task did not match'
Assert-NoRemoval
$passed++
New-Case 'foreign-firewall'
$script:port = '444'
Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'did not match the wizard rule'
Assert-NoRemoval
$passed++
New-Case 'unowned-data'
$settings.DataDirectory = $separate
Copy-Record $settingsPath $settings
Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'expected PlateLog installation permissions'
Assert-NoRemoval
$passed++
New-Case 'pending-update'
Copy-Record (Join-Path $config 'update-status.json') @{ state = 'applying' }
Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'Resolve the pending PlateLog update'
Assert-NoRemoval
$passed++
New-Case 'held-update-lock'
$busy = [IO.File]::Open((Join-Path $config 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try { Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'update lock is unavailable' }
finally { $busy.Dispose() }
Assert-NoRemoval
$passed++
New-Case 'external-certificate'
Copy-Record (Join-Path $config 'certificate.json') @{ Mode = 'ITManaged'; CertificatePath = (Join-Path $media 'it.crt') }
Assert-Blocked { Invoke-Case @('1','REMOVE PLATELOG') } 'IT-managed certificate material is inside a removal folder'
Assert-NoRemoval
$passed++
New-Case 'linked-data'
$script:linkedFolder = $dataPath
Assert-Blocked { Invoke-Case @('2','DELETE PLATELOG DATA') } 'link or junction inside the uninstall folder'
Assert-NoRemoval
Assert-Case (Test-Path -LiteralPath (Join-Path $separate 'retained.zip')) 'Junction target changed.'
$passed++
Write-Host "PLATELOG_WINDOWS_UNINSTALL_CASES_PASS: $passed"
Write-Host "Fixture folder: $root"
