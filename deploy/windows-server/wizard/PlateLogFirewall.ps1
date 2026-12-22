#Requires -Version 5.1

function ConvertTo-PlateLogFirewallScope([string]$Value) {
    if ($Value.Trim() -ieq 'Any') { return 'Any' }
    $entries = $Value -split ','
    if ($entries.Count -gt 64) { throw 'Enter up to 64 approved IPv4 addresses or subnets.' }
    $approved = foreach ($entry in $entries) {
        $item = $entry.Trim()
        $ip = $null
        if ($item -notmatch '^((?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){3})(?:/([1-9]|[12][0-9]|3[0-2]))?$' -or
            ![Net.IPAddress]::TryParse($Matches[1], [ref]$ip) -or $ip.Equals([Net.IPAddress]::Any)) {
            throw 'Enter approved IPv4 addresses or subnets separated by commas, such as 192.0.2.15, 192.0.2.0/24.'
        }
        $item
    }
    $approved | Select-Object -Unique
}

function Add-PlateLogFirewallRule {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$DisplayName,
        [Parameter(Mandatory)][ValidateSet(443,8766)][int]$Port,
        [Parameter(Mandatory)][string[]]$Addresses
    )

    $scope = @(ConvertTo-PlateLogFirewallScope ($Addresses -join ','))
    if ((Get-NetFirewallRule -Name $Name -PolicyStore PersistentStore -ErrorAction SilentlyContinue) -or
        (Get-NetFirewallRule -Name $Name -PolicyStore ActiveStore -ErrorAction SilentlyContinue)) {
        throw "Windows Firewall already has a rule named $Name. Review it with IT."
    }
    $null = New-NetFirewallRule -Name $Name -DisplayName $DisplayName -Group 'PlateLog' -PolicyStore PersistentStore `
        -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress $scope `
        -Profile Any -Enabled True -EdgeTraversalPolicy Block -ErrorAction Stop

    try {
        $active = @(Get-NetFirewallRule -Name $Name -PolicyStore ActiveStore -ErrorAction Stop)
        if ($active.Count -ne 1 -or $active[0].Enabled -ne 'True' -or
            $active[0].Action -ne 'Allow' -or $active[0].Direction -ne 'Inbound') {
            throw 'The rule is absent or disabled in the effective firewall policy.'
        }
    } catch {
        try {
            Remove-NetFirewallRule -Name $Name -PolicyStore PersistentStore -ErrorAction Stop
        } catch {
            throw "Local rule $Name was created but could not be verified or removed. Review Windows Firewall policy with IT."
        }
        throw "Local rule $Name did not appear in the effective firewall policy. Ask IT to configure it through Group Policy."
    }
}
