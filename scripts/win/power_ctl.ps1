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
    [int]$ProcThrottleMax1Ac = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcThrottleMax1Dc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfBoostModeAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfBoostModeDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMaxAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMaxDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMax1Ac = -1,

    [Parameter(Mandatory = $false)]
    [int]$ProcFreqMax1Dc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfEppAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfEppDc = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfEpp1Ac = -1,

    [Parameter(Mandatory = $false)]
    [int]$PerfEpp1Dc = -1,

    [Parameter(Mandatory = $false)]
    [int]$IntelGfxPowerAc = -1,

    [Parameter(Mandatory = $false)]
    [int]$IntelGfxPowerDc = -1
)

$ErrorActionPreference = 'Stop'

# GUIDs verificados de Windows PowerCfg (100% estandar, cero Ring-0)
# Incluye controles hibridos separados Class 0 (E-cores / general) y Class 1 (P-cores) + EPP
$SUB_PROCESSOR        = '54533251-82be-4824-96c1-47b60b740d00'
$GUID_PROCTHROTTLE    = 'bc5038f7-23e0-4960-96da-33abaf5935ec'
$GUID_PROCTHROTTLE1   = 'bc5038f7-23e0-4960-96da-33abaf5935ed'
$GUID_PERFBOOSTMODE   = 'be337238-0d82-4146-a960-4f3749d470c7'
$GUID_PROCFREQMAX     = '75b0ae3f-bce0-45a7-8c89-c9611c25e100'
$GUID_PROCFREQMAX1    = '75b0ae3f-bce0-45a7-8c89-c9611c25e101'
$GUID_PERFEPP         = '36687f9e-e3a5-4dbf-b1dc-15eb381c6863'
$GUID_PERFEPP1        = '36687f9e-e3a5-4dbf-b1dc-15eb381c6864'
$SUB_INTEL_GFX        = '44f3beca-a7c0-460e-9df2-bb8b99e0cba6'
$GUID_INTEL_GFX_PWR   = '3619c3f2-afb2-4afc-b0e9-e7fef372de36'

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

    # /qh incluye GUIDs ocultos (PROCFREQMAX1, PROCTHROTTLEMAX1, PERFEPP, PERFEPP1)
    $res = Invoke-PowerCfgSafe -Arguments @('/qh', 'SCHEME_CURRENT', $SubgroupGuid, $SettingGuid)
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

function Get-ActiveSchemeInfo {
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
    return @{
        guid = $guid
        name = $name
    }
}

function Get-CurrentPowerState {
    $scheme = Get-ActiveSchemeInfo

    $throttle  = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCTHROTTLE
    $throttle1 = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCTHROTTLE1
    $boost     = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFBOOSTMODE
    $freqMax   = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCFREQMAX
    $freqMax1  = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCFREQMAX1
    $epp       = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFEPP
    $epp1      = Get-PowerSettingAcDc -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFEPP1
    $intelGfx  = Get-PowerSettingAcDc -SubgroupGuid $SUB_INTEL_GFX -SettingGuid $GUID_INTEL_GFX_PWR

    return [ordered]@{
        scheme_guid         = $scheme.guid
        scheme_name         = $scheme.name
        procthrottlemax_ac  = $throttle.ac
        procthrottlemax_dc  = $throttle.dc
        procthrottlemax1_ac = $throttle1.ac
        procthrottlemax1_dc = $throttle1.dc
        perf_boost_mode_ac  = $boost.ac
        perf_boost_mode_dc  = $boost.dc
        proc_freq_max_ac    = $freqMax.ac
        proc_freq_max_dc    = $freqMax.dc
        proc_freq_max1_ac   = $freqMax1.ac
        proc_freq_max1_dc   = $freqMax1.dc
        perf_epp_ac         = $epp.ac
        perf_epp_dc         = $epp.dc
        perf_epp1_ac        = $epp1.ac
        perf_epp1_dc        = $epp1.dc
        intel_gfx_power_ac  = $intelGfx.ac
        intel_gfx_power_dc  = $intelGfx.dc
    }
}

function Set-PowerSettingPair {
    param(
        [string]$SubgroupGuid,
        [string]$SettingGuid,
        [string]$Label,
        [int]$AcValue,
        [int]$DcValue,
        [int]$MinValue,
        [int]$MaxValue,
        [bool]$Optional,
        [System.Collections.ArrayList]$Warnings
    )

    $applyAc = ($AcValue -ge $MinValue -and $AcValue -le $MaxValue)
    $applyDc = ($DcValue -ge $MinValue -and $DcValue -le $MaxValue)
    if (-not $applyAc -and -not $applyDc) {
        return $false
    }

    if ($Optional) {
        $check = Get-PowerSettingAcDc -SubgroupGuid $SubgroupGuid -SettingGuid $SettingGuid
        if (-not $check.exists) {
            return $false
        }
    }

    $didChange = $false
    if ($applyAc) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setacvalueindex', 'SCHEME_CURRENT', $SubgroupGuid, $SettingGuid, [string]$AcValue)
        if ($res.exit_code -eq 0) {
            $didChange = $true
        } else {
            [void]$Warnings.Add("No se pudo aplicar $Label AC=$AcValue")
        }
    }
    if ($applyDc) {
        $res = Invoke-PowerCfgSafe -Arguments @('/setdcvalueindex', 'SCHEME_CURRENT', $SubgroupGuid, $SettingGuid, [string]$DcValue)
        if ($res.exit_code -eq 0) {
            $didChange = $true
        } else {
            [void]$Warnings.Add("No se pudo aplicar $Label DC=$DcValue")
        }
    }
    return $didChange
}

function Set-PowerValues {
    param(
        [string]$TargetGuid,
        [int]$ThrottleAc,
        [int]$ThrottleDc,
        [int]$Throttle1Ac,
        [int]$Throttle1Dc,
        [int]$BoostAc,
        [int]$BoostDc,
        [int]$FreqAc,
        [int]$FreqDc,
        [int]$Freq1Ac,
        [int]$Freq1Dc,
        [int]$EppAc,
        [int]$EppDc,
        [int]$Epp1Ac,
        [int]$Epp1Dc,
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

    # 1. PROCTHROTTLEMAX (Class 0 / E-cores / general: 5..100 %)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCTHROTTLE -Label 'PROCTHROTTLEMAX' `
            -AcValue $ThrottleAc -DcValue $ThrottleDc -MinValue 5 -MaxValue 100 -Optional $false -Warnings $warnings) {
        $changed = $true
    }

    # 2. PROCTHROTTLEMAX1 (Class 1 / P-cores: 5..100 %, opcional en CPUs no hibridos)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCTHROTTLE1 -Label 'PROCTHROTTLEMAX1' `
            -AcValue $Throttle1Ac -DcValue $Throttle1Dc -MinValue 5 -MaxValue 100 -Optional $true -Warnings $warnings) {
        $changed = $true
    }

    # 3. PERFBOOSTMODE (0..6)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFBOOSTMODE -Label 'PERFBOOSTMODE' `
            -AcValue $BoostAc -DcValue $BoostDc -MinValue 0 -MaxValue 6 -Optional $false -Warnings $warnings) {
        $changed = $true
    }

    # 4. PROCFREQMAX (Class 0 / E-cores / general: 0 = sin limite, >0 = MHz)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCFREQMAX -Label 'PROCFREQMAX' `
            -AcValue $FreqAc -DcValue $FreqDc -MinValue 0 -MaxValue ([int]::MaxValue) -Optional $false -Warnings $warnings) {
        $changed = $true
    }

    # 5. PROCFREQMAX1 (Class 1 / P-cores: 0 = sin limite, >0 = MHz, opcional en CPUs no hibridos)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PROCFREQMAX1 -Label 'PROCFREQMAX1' `
            -AcValue $Freq1Ac -DcValue $Freq1Dc -MinValue 0 -MaxValue ([int]::MaxValue) -Optional $true -Warnings $warnings) {
        $changed = $true
    }

    # 6. PERFEPP (EPP E-cores / Class 0: 0..100 %, opcional si no existe)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFEPP -Label 'PERFEPP' `
            -AcValue $EppAc -DcValue $EppDc -MinValue 0 -MaxValue 100 -Optional $true -Warnings $warnings) {
        $changed = $true
    }

    # 7. PERFEPP1 (EPP P-cores / Class 1: 0..100 %, opcional en CPUs no hibridos)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_PROCESSOR -SettingGuid $GUID_PERFEPP1 -Label 'PERFEPP1' `
            -AcValue $Epp1Ac -DcValue $Epp1Dc -MinValue 0 -MaxValue 100 -Optional $true -Warnings $warnings) {
        $changed = $true
    }

    # 8. Intel(R) Graphics Power Plan (0=Battery, 1=Balanced, 2=MaxPerf, omitir sin error en AMD)
    if (Set-PowerSettingPair -SubgroupGuid $SUB_INTEL_GFX -SettingGuid $GUID_INTEL_GFX_PWR -Label 'Intel GFX Power' `
            -AcValue $GfxAc -DcValue $GfxDc -MinValue 0 -MaxValue 2 -Optional $true -Warnings $warnings) {
        $changed = $true
    }

    if ($changed) {
        $activeInfo = Get-ActiveSchemeInfo
        $reactivateGuid = if (-not [string]::IsNullOrWhiteSpace($TargetGuid)) {
            $TargetGuid
        } elseif (-not [string]::IsNullOrWhiteSpace($activeInfo.guid)) {
            $activeInfo.guid
        } else {
            'SCHEME_CURRENT'
        }
        $null = Invoke-PowerCfgSafe -Arguments @('/setactive', $reactivateGuid)
    }

    return @($warnings)
}

try {
    if ($Action -eq 'get') {
        $state = Get-CurrentPowerState
        $out = [ordered]@{
            ok                  = $true
            action              = 'get'
            scheme_guid         = $state.scheme_guid
            scheme_name         = $state.scheme_name
            procthrottlemax_ac  = $state.procthrottlemax_ac
            procthrottlemax_dc  = $state.procthrottlemax_dc
            procthrottlemax1_ac = $state.procthrottlemax1_ac
            procthrottlemax1_dc = $state.procthrottlemax1_dc
            perf_boost_mode_ac  = $state.perf_boost_mode_ac
            perf_boost_mode_dc  = $state.perf_boost_mode_dc
            proc_freq_max_ac    = $state.proc_freq_max_ac
            proc_freq_max_dc    = $state.proc_freq_max_dc
            proc_freq_max1_ac   = $state.proc_freq_max1_ac
            proc_freq_max1_dc   = $state.proc_freq_max1_dc
            perf_epp_ac         = $state.perf_epp_ac
            perf_epp_dc         = $state.perf_epp_dc
            perf_epp1_ac        = $state.perf_epp1_ac
            perf_epp1_dc        = $state.perf_epp1_dc
            intel_gfx_power_ac  = $state.intel_gfx_power_ac
            intel_gfx_power_dc  = $state.intel_gfx_power_dc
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
            -Throttle1Ac $ProcThrottleMax1Ac `
            -Throttle1Dc $ProcThrottleMax1Dc `
            -BoostAc $PerfBoostModeAc `
            -BoostDc $PerfBoostModeDc `
            -FreqAc $ProcFreqMaxAc `
            -FreqDc $ProcFreqMaxDc `
            -Freq1Ac $ProcFreqMax1Ac `
            -Freq1Dc $ProcFreqMax1Dc `
            -EppAc $PerfEppAc `
            -EppDc $PerfEppDc `
            -Epp1Ac $PerfEpp1Ac `
            -Epp1Dc $PerfEpp1Dc `
            -GfxAc $IntelGfxPowerAc `
            -GfxDc $IntelGfxPowerDc
        $current = Get-CurrentPowerState
        $out = [ordered]@{
            ok       = $true
            action   = 'apply'
            previous = $previous
            applied  = [ordered]@{
                scheme_guid         = $SchemeGuid
                procthrottlemax_ac  = if ($ProcThrottleMaxAc -ge 0) { $ProcThrottleMaxAc } else { $null }
                procthrottlemax_dc  = if ($ProcThrottleMaxDc -ge 0) { $ProcThrottleMaxDc } else { $null }
                procthrottlemax1_ac = if ($ProcThrottleMax1Ac -ge 0) { $ProcThrottleMax1Ac } else { $null }
                procthrottlemax1_dc = if ($ProcThrottleMax1Dc -ge 0) { $ProcThrottleMax1Dc } else { $null }
                perf_boost_mode_ac  = if ($PerfBoostModeAc -ge 0) { $PerfBoostModeAc } else { $null }
                perf_boost_mode_dc  = if ($PerfBoostModeDc -ge 0) { $PerfBoostModeDc } else { $null }
                proc_freq_max_ac    = if ($ProcFreqMaxAc -ge 0) { $ProcFreqMaxAc } else { $null }
                proc_freq_max_dc    = if ($ProcFreqMaxDc -ge 0) { $ProcFreqMaxDc } else { $null }
                proc_freq_max1_ac   = if ($ProcFreqMax1Ac -ge 0) { $ProcFreqMax1Ac } else { $null }
                proc_freq_max1_dc   = if ($ProcFreqMax1Dc -ge 0) { $ProcFreqMax1Dc } else { $null }
                perf_epp_ac         = if ($PerfEppAc -ge 0) { $PerfEppAc } else { $null }
                perf_epp_dc         = if ($PerfEppDc -ge 0) { $PerfEppDc } else { $null }
                perf_epp1_ac        = if ($PerfEpp1Ac -ge 0) { $PerfEpp1Ac } else { $null }
                perf_epp1_dc        = if ($PerfEpp1Dc -ge 0) { $PerfEpp1Dc } else { $null }
                intel_gfx_power_ac  = if ($IntelGfxPowerAc -ge 0) { $IntelGfxPowerAc } else { $null }
                intel_gfx_power_dc  = if ($IntelGfxPowerDc -ge 0) { $IntelGfxPowerDc } else { $null }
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
            -Throttle1Ac $ProcThrottleMax1Ac `
            -Throttle1Dc $ProcThrottleMax1Dc `
            -BoostAc $PerfBoostModeAc `
            -BoostDc $PerfBoostModeDc `
            -FreqAc $ProcFreqMaxAc `
            -FreqDc $ProcFreqMaxDc `
            -Freq1Ac $ProcFreqMax1Ac `
            -Freq1Dc $ProcFreqMax1Dc `
            -EppAc $PerfEppAc `
            -EppDc $PerfEppDc `
            -Epp1Ac $PerfEpp1Ac `
            -Epp1Dc $PerfEpp1Dc `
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
