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
    [int]$ProcThrottleMaxDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfBoostModeAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfBoostModeDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMaxAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMaxDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$IntelGfxPowerAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$IntelGfxPowerDc = -1
)

$ErrorActionPreference = 'Stop'

# GUIDs verificados de Windows PowerCfg (100% estandar, cero Ring-0)
$SUB_PROCESSOR       = '54533251-82be-4824-96c1-47b60b740d00'
$GUID_PROCTHROTTLE   = 'bc5038f7-23e0-4960-96da-33abaf5935ec'
$GUID_PERFBOOSTMODE  = 'be337238-0d82-4146-a960-4f3749d470c7'
$GUID_PROCFREQMAX    = '75b0ae3f-bce0-45a7-8c89-c9611c25e100'
$SUB_INTEL_GFX       = '44f3beca-a7c0-460e-9df2-bb8b99e0cba6'
$GUID_INTEL_GFX_PWR  = '3619c3f2-afb2-4afc-b0e9-e7fef372de36'

function Invoke-PowerCfgSafe {
    param([string[]]$Arguments)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = @(& powercfg @Arguments 2>&1)
        $code = $LASTEXITCODE
        return @{
            exit_code = $code
            lines     = $output
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

function Get-PowerSettingAcDc {
    param(
        [string]$SubgroupGuid,
        [string]$SettingGuid
    )

    $res = Invoke-PowerCfgSafe -Arguments @('/query', 'SCHEME_CURRENT', $SubgroupGuid, $SettingGuid)
    if ($res.exit_code -ne 0) {
        return @{
            exists = $false
            ac     = $null
            dc     = $null
        }
    }

    $hexValues = New-Object System.Collections.ArrayList
    foreach ($lineObj in $res.lines) {
        $line = [string]$lineObj
        if ($line -match ':\s*0x([0-9a-fA-F]{1,8})\s*$') {
            $val64 = [Convert]::ToInt64($Matches[1], 16)
            [void]$hexValues.Add($val64)
        }
    }

    if ($hexValues.Count -ge 2) {
        $acRaw = [int64]$hexValues[$hexValues.Count - 2]
        $dcRaw = [int64]$hexValues[$hexValues.Count - 1]
        $acVal = if ($acRaw -le [int]::MaxValue) { [int]$acRaw } else { $acRaw }
        $dcVal = if ($dcRaw -le [int]::MaxValue) { [int]$dcRaw } else { $dcRaw }
        return @{
            exists = $true
            ac     = $acVal
            dc     = $dcVal
        }
    }

    return @{
        exists = $false
        ac     = $null
        dc     = $null
    }
}

function Get-CurrentPowerState {
    $guid = $null
    $name = $null

    $activeRes = Invoke-PowerCfgSafe -Arguments @('/getactivescheme')
    $activeOut = ($activeRes.lines | ForEach-Object { [string]$_ }) -join "`n"
    if ($activeOut -match '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})') {
        $guid = $Matches[1]
    }
    if ($activeOut -match '\(([^)]+)\)\s*$') {
        $name = $Matches[1].Trim()
    }

    $throttle = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCTHROTTLE
    $boost    = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFBOOSTMODE
    $freqMax  = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCFREQMAX
    $intelGfx = Get-PowerSettingAcDc -SubgroupGuid $SUB_INTEL_GFX -SettingGuid $GUID_INTEL_GFX_PWR

    return [ordered]@{
        scheme_guid        = $guid
        scheme_name        = $name
        procthrottlemax_ac = $throttle.ac
        procthrottlemax_dc = $throttle.dc
        perf_boost_mode_ac = $boost.ac
        perf_boost_mode_dc = $boost.dc
        proc_freq_max_ac   = $freqMax.ac
        proc_freq_max_dc   = $freqMax.dc
        intel_gfx_power_ac = $intelGfx.ac
        intel_gfx_power_dc = $intelGfx.dc
    }
}

function Set-PowerValues {
    param(
        [string]$TargetGuid,
        [int]$ThrottleAc,
        [int]$ThrottleDc,
        [int]$BoostAc,
        [int]$BoostDc,
        [int]$FreqAc,
        [int]$FreqDc,
        [int]$GfxAc,
        [int]$GfxDc
    )

    $warnings = New-Object System.Collections.ArrayList

    if (-not [string]::IsNullOrWhiteSpace($TargetGuid)) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setactive', $TargetGuid)
        if ($res.exit_code -ne 0) {
            [void]$warnings.Add("No se pudo activar el plan $TargetGuid")
        }
    }

    $changed = $false

    # 1. PROCTHROTTLEMAX (5..100 %)
    if ($ThrottleAc -ge 5 -and $ThrottleAc -le 100) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setacvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PROCTHROTTLE, [string]$ThrottleAc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PROCTHROTTLEMAX AC=$ThrottleAc") }
    }
    if ($ThrottleDc -ge 5 -and $ThrottleDc -le 100) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setdcvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PROCTHROTTLE, [string]$ThrottleDc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PROCTHROTTLEMAX DC=$ThrottleDc") }
    }

    # 2. PERFBOOSTMODE (0..6)
    if ($BoostAc -ge 0 -and $BoostAc -le 6) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setacvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PERFBOOSTMODE, [string]$BoostAc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PERFBOOSTMODE AC=$BoostAc") }
    }
    if ($BoostDc -ge 0 -and $BoostDc -le 6) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setdcvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PERFBOOSTMODE, [string]$BoostDc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PERFBOOSTMODE DC=$BoostDc") }
    }

    # 3. PROCFREQMAX (0 = sin limite, >0 = MHz)
    if ($FreqAc -ge 0) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setacvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PROCFREQMAX, [string]$FreqAc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PROCFREQMAX AC=$FreqAc") }
    }
    if ($FreqDc -ge 0) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setdcvalueindex', 'SCHEME_CURRENT', $SUB_PROCESSOR, $GUID_PROCFREQMAX, [string]$FreqDc)
        if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar PROCFREQMAX DC=$FreqDc") }
    }

    # 4. Intel(R) Graphics Power Plan (0=Battery, 1=Balanced, 2=MaxPerf) - omitir sin error si no existe (ej. AMD)
    if (($GfxAc -ge 0 -and $GfxAc -le 2) -or ($GfxDc -ge 0 -and $GfxDc -le 2)) {
        $gfxCheck = Get-PowerSettingAcDc -SubgroupGuid $SUB_INTEL_GFX -SettingGuid $GUID_INTEL_GFX_PWR
        if ($gfxCheck.exists) {
            if ($GfxAc -ge 0 -and $GfxAc -le 2) {
                $res = Invoke-PowerCfgSafe -Arguments @('/setacvalueindex', 'SCHEME_CURRENT', $SUB_INTEL_GFX, $GUID_INTEL_GFX_PWR, [string]$GfxAc)
                if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar Intel GFX Power AC=$GfxAc") }
            }
            if ($GfxDc -ge 0 -and $GfxDc -le 2) {
                $res = Invoke-PowerCfgSafe -Arguments @('/setdcvalueindex', 'SCHEME_CURRENT', $SUB_INTEL_GFX, $GUID_INTEL_GFX_PWR, [string]$GfxDc)
                if ($res.exit_code -eq 0) { $changed = $true } else { [void]$warnings.Add("No se pudo aplicar Intel GFX Power DC=$GfxDc") }
            }
        }
    }

    if ($changed) {
        $null = Invoke-PowerCfgSafe -Arguments @('/setactive', 'SCHEME_CURRENT')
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
            perf_boost_mode_ac = $state.perf_boost_mode_ac
            perf_boost_mode_dc = $state.perf_boost_mode_dc
            proc_freq_max_ac   = $state.proc_freq_max_ac
            proc_freq_max_dc   = $state.proc_freq_max_dc
            intel_gfx_power_ac = $state.intel_gfx_power_ac
            intel_gfx_power_dc = $state.intel_gfx_power_dc
        }
        $out | ConvertTo-Json -Depth 5
        exit 0
    }

    if ($Action -eq 'apply') {
        $previous = Get-CurrentPowerState
        $warnings = Set-PowerValues `
            -TargetGuid $SchemeGuid `
            -ThrottleAc $ProcThrottleMaxAc `
            -ThrottleDc $ProcThrottleMaxDc `
            -BoostAc $PerfBoostModeAc `
            -BoostDc $PerfBoostModeDc `
            -FreqAc $ProcFreqMaxAc `
            -FreqDc $ProcFreqMaxDc `
            -GfxAc $IntelGfxPowerAc `
            -GfxDc $IntelGfxPowerDc
        $current = Get-CurrentPowerState
        $out = [ordered]@{
            ok       = $true
            action   = 'apply'
            previous = $previous
            applied  = [ordered]@{
                scheme_guid        = $SchemeGuid
                procthrottlemax_ac = if ($ProcThrottleMaxAc -ge 0) { $ProcThrottleMaxAc } else { $null }
                procthrottlemax_dc = if ($ProcThrottleMaxDc -ge 0) { $ProcThrottleMaxDc } else { $null }
                perf_boost_mode_ac = if ($PerfBoostModeAc -ge 0) { $PerfBoostModeAc } else { $null }
                perf_boost_mode_dc = if ($PerfBoostModeDc -ge 0) { $PerfBoostModeDc } else { $null }
                proc_freq_max_ac   = if ($ProcFreqMaxAc -ge 0) { $ProcFreqMaxAc } else { $null }
                proc_freq_max_dc   = if ($ProcFreqMaxDc -ge 0) { $ProcFreqMaxDc } else { $null }
                intel_gfx_power_ac = if ($IntelGfxPowerAc -ge 0) { $IntelGfxPowerAc } else { $null }
                intel_gfx_power_dc = if ($IntelGfxPowerDc -ge 0) { $IntelGfxPowerDc } else { $null }
            }
            current  = $current
            warnings = $warnings
        }
        $out | ConvertTo-Json -Depth 6
        exit 0
    }

    if ($Action -eq 'restore') {
        $before = Get-CurrentPowerState
        $warnings = Set-PowerValues `
            -TargetGuid $SchemeGuid `
            -ThrottleAc $ProcThrottleMaxAc `
            -ThrottleDc $ProcThrottleMaxDc `
            -BoostAc $PerfBoostModeAc `
            -BoostDc $PerfBoostModeDc `
            -FreqAc $ProcFreqMaxAc `
            -FreqDc $ProcFreqMaxDc `
            -GfxAc $IntelGfxPowerAc `
            -GfxDc $IntelGfxPowerDc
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
