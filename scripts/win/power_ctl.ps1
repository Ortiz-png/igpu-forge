[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('get', 'apply', 'restore')]
    [string]$Action,

    [Parameter(Mandatory = $false)]
    [string]$SchemeGuid = '',

    [Parameter(Mandatory = $false)]
    [int]$ProcThrottleMaxAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcThrottleMaxDc = -1
)

$ErrorActionPreference = 'Stop'

function Get-CurrentPowerState {
    $guid = $null
    $name = $null
    $acPct = $null
    $dcPct = $null

    $activeOut = (& powercfg /getactivescheme 2>$null) -join "`n"
    if ($activeOut -match '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})') {
        $guid = $Matches[1]
    }
    if ($activeOut -match '\(([^)]+)\)\s*$') {
        $name = $Matches[1].Trim()
    }

    $qLines = @(& powercfg /query SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX 2>$null)
    $hexValues = New-Object System.Collections.ArrayList
    foreach ($line in $qLines) {
        if ($line -match ':\s*0x([0-9a-fA-F]{1,8})\s*$') {
            $val = [Convert]::ToInt32($Matches[1], 16)
            if ($val -ge 0 -and $val -le 100) {
                [void]$hexValues.Add($val)
            }
        }
    }
    if ($hexValues.Count -ge 2) {
        $acPct = [int]$hexValues[$hexValues.Count - 2]
        $dcPct = [int]$hexValues[$hexValues.Count - 1]
    }

    return [ordered]@{
        scheme_guid        = $guid
        scheme_name        = $name
        procthrottlemax_ac = $acPct
        procthrottlemax_dc = $dcPct
    }
}

function Set-PowerValues {
    param(
        [string]$TargetGuid,
        [int]$AcVal,
        [int]$DcVal
    )

    $warnings = New-Object System.Collections.ArrayList

    if (-not [string]::IsNullOrWhiteSpace($TargetGuid)) {
        $null = & powercfg /setactive $TargetGuid 2>&1
        if ($LASTEXITCODE -ne 0) {
            [void]$warnings.Add("No se pudo activar el plan $TargetGuid")
        }
    }

    $changed = $false
    if ($AcVal -ge 5 -and $AcVal -le 100) {
        $null = & powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX $AcVal 2>&1
        if ($LASTEXITCODE -eq 0) {
            $changed = $true
        } else {
            [void]$warnings.Add("No se pudo aplicar PROCTHROTTLEMAX AC=$AcVal")
        }
    }

    if ($DcVal -ge 5 -and $DcVal -le 100) {
        $null = & powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX $DcVal 2>&1
        if ($LASTEXITCODE -eq 0) {
            $changed = $true
        } else {
            [void]$warnings.Add("No se pudo aplicar PROCTHROTTLEMAX DC=$DcVal")
        }
    }

    if ($changed) {
        $null = & powercfg /setactive SCHEME_CURRENT 2>&1
    }

    return @($warnings)
}

try {
    if ($Action -eq 'get') {
        $state = Get-CurrentPowerState
        $out = [ordered]@{
            ok                 = $true
            action             = 'get'
            scheme_guid        = $state.scheme_guid
            scheme_name        = $state.scheme_name
            procthrottlemax_ac = $state.procthrottlemax_ac
            procthrottlemax_dc = $state.procthrottlemax_dc
        }
        $out | ConvertTo-Json -Depth 5
        exit 0
    }

    if ($Action -eq 'apply') {
        $previous = Get-CurrentPowerState
        $warnings = Set-PowerValues -TargetGuid $SchemeGuid -AcVal $ProcThrottleMaxAc -DcVal $ProcThrottleMaxDc
        $current = Get-CurrentPowerState
        $out = [ordered]@{
            ok       = $true
            action   = 'apply'
            previous = $previous
            applied  = [ordered]@{
                scheme_guid        = $SchemeGuid
                procthrottlemax_ac = if ($ProcThrottleMaxAc -ge 0) { $ProcThrottleMaxAc } else { $null }
                procthrottlemax_dc = if ($ProcThrottleMaxDc -ge 0) { $ProcThrottleMaxDc } else { $null }
            }
            current  = $current
            warnings = $warnings
        }
        $out | ConvertTo-Json -Depth 6
        exit 0
    }

    if ($Action -eq 'restore') {
        $before = Get-CurrentPowerState
        $warnings = Set-PowerValues -TargetGuid $SchemeGuid -AcVal $ProcThrottleMaxAc -DcVal $ProcThrottleMaxDc
        $current = Get-CurrentPowerState
        $out = [ordered]@{
            ok       = $true
            action   = 'restore'
            before   = $before
            restored = $current
            warnings = $warnings
        }
        $out | ConvertTo-Json -Depth 6
        exit 0
    }
} catch {
    $errObj = [ordered]@{
        ok     = $false
        action = $Action
        error  = $_.Exception.Message
    }
    $errObj | ConvertTo-Json -Depth 4
    exit 1
}
