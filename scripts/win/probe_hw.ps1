[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

function Get-PowerState {
    $schemeGuid = $null
    $schemeName = $null
    $acPct = $null
    $dcPct = $null

    try {
        $activeOut = (& powercfg /getactivescheme 2>$null) -join "`n"
        if ($activeOut -match '([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})') {
            $schemeGuid = $Matches[1]
        }
        if ($activeOut -match '\(([^)]+)\)\s*$') {
            $schemeName = $Matches[1].Trim()
        }
    } catch {}

    try {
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
    } catch {}

    return [ordered]@{
        scheme_guid        = $schemeGuid
        scheme_name        = $schemeName
        procthrottlemax_ac = $acPct
        procthrottlemax_dc = $dcPct
    }
}

function Get-GpuVendor {
    param([string]$Name, [string]$Compat)
    $haystack = (($Name + ' ' + $Compat)).ToLowerInvariant()
    if ($haystack -like '*intel*') { return 'Intel' }
    if ($haystack -like '*amd*' -or $haystack -like '*radeon*' -or $haystack -like '*ati*') { return 'AMD' }
    if ($haystack -like '*nvidia*' -or $haystack -like '*geforce*' -or $haystack -like '*rtx*' -or $haystack -like '*gtx*') { return 'NVIDIA' }
    return 'Unknown'
}

try {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem
    $cpu = @(Get-CimInstance -ClassName Win32_Processor)[0]
    $gpus = @(Get-CimInstance -ClassName Win32_VideoController)
    $dimmsRaw = @(Get-CimInstance -ClassName Win32_PhysicalMemory)

    $dimms = New-Object System.Collections.ArrayList
    $totalRamBytes = [uint64]0
    foreach ($d in $dimmsRaw) {
        $capBytes = [uint64]$d.Capacity
        $totalRamBytes = $totalRamBytes + $capBytes
        $capMb = [math]::Round($capBytes / 1MB, 0)
        $speedVal = $null
        if ($null -ne $d.ConfiguredClockSpeed -and [int]$d.ConfiguredClockSpeed -gt 0) {
            $speedVal = [int]$d.ConfiguredClockSpeed
        } elseif ($null -ne $d.Speed -and [int]$d.Speed -gt 0) {
            $speedVal = [int]$d.Speed
        }
        [void]$dimms.Add([ordered]@{
            device_locator = [string]$d.DeviceLocator
            capacity_mb    = [int]$capMb
            speed_mhz      = $speedVal
            manufacturer   = ([string]$d.Manufacturer).Trim()
            part_number    = ([string]$d.PartNumber).Trim()
        })
    }

    $totalRamMb = [int][math]::Round($totalRamBytes / 1MB, 0)
    $dimmCount = $dimms.Count
    $flexMode = $false
    $dualChannelCeilingMb = $null
    $memoryTopology = 'unknown'

    if ($dimmCount -eq 1) {
        $memoryTopology = 'single-channel'
        $dualChannelCeilingMb = 0
    } elseif ($dimmCount -ge 2) {
        $capacities = @($dimms | ForEach-Object { [int]$_.capacity_mb })
        $uniqueCaps = @($capacities | Sort-Object -Unique)
        $minCap = ($capacities | Measure-Object -Minimum).Minimum
        if ($uniqueCaps.Count -gt 1) {
            $flexMode = $true
            $memoryTopology = 'flex-mode-asymmetric'
            $dualChannelCeilingMb = [int]($minCap * 2)
        } else {
            $memoryTopology = 'dual-channel-symmetric'
            $dualChannelCeilingMb = $totalRamMb
        }
    }

    $gpuList = New-Object System.Collections.ArrayList
    $selectedGpu = $null
    $monitorWidth = 1920
    $monitorHeight = 1080
    $monitorHz = 60

    foreach ($g in $gpus) {
        $vendor = Get-GpuVendor -Name ([string]$g.Name) -Compat ([string]$g.AdapterCompatibility)
        $vramMb = 0
        if ($null -ne $g.AdapterRAM -and [uint64]$g.AdapterRAM -gt 0) {
            $vramMb = [int][math]::Round([uint64]$g.AdapterRAM / 1MB, 0)
        }
        $gEntry = [ordered]@{
            name           = ([string]$g.Name).Trim()
            vendor         = $vendor
            driver_version = ([string]$g.DriverVersion).Trim()
            vram_mb        = $vramMb
            pnp_device_id  = ([string]$g.PNPDeviceID).Trim()
            width          = if ($null -ne $g.CurrentHorizontalResolution) { [int]$g.CurrentHorizontalResolution } else { 0 }
            height         = if ($null -ne $g.CurrentVerticalResolution) { [int]$g.CurrentVerticalResolution } else { 0 }
            refresh_hz     = if ($null -ne $g.CurrentRefreshRate) { [int]$g.CurrentRefreshRate } else { 0 }
        }
        [void]$gpuList.Add($gEntry)

        if ($gEntry.width -gt 0 -and $gEntry.height -gt 0) {
            $monitorWidth = $gEntry.width
            $monitorHeight = $gEntry.height
            if ($gEntry.refresh_hz -gt 0) {
                $monitorHz = $gEntry.refresh_hz
            }
        }

        if ($null -eq $selectedGpu) {
            $selectedGpu = $gEntry
        } else {
            $isIntegrated = ($vendor -eq 'Intel' -or ($vendor -eq 'AMD' -and ($gEntry.name -match 'Radeon\(TM\)|Graphics|Vega|780M|680M|890M')))
            $prevIntegrated = ($selectedGpu.vendor -eq 'Intel' -or ($selectedGpu.vendor -eq 'AMD' -and ($selectedGpu.name -match 'Radeon\(TM\)|Graphics|Vega|780M|680M|890M')))
            if ($isIntegrated -and -not $prevIntegrated) {
                $selectedGpu = $gEntry
            }
        }
    }

    if ($null -eq $selectedGpu) {
        $selectedGpu = [ordered]@{
            name           = 'Unknown GPU'
            vendor         = 'Unknown'
            driver_version = ''
            vram_mb        = 0
            pnp_device_id  = ''
            width          = $monitorWidth
            height         = $monitorHeight
            refresh_hz     = $monitorHz
        }
    }

    $power = Get-PowerState

    $result = [ordered]@{
        ok = $true
        os = [ordered]@{
            caption      = ([string]$os.Caption).Trim()
            version      = ([string]$os.Version).Trim()
            build_number = ([string]$os.BuildNumber).Trim()
            architecture = ([string]$os.OSArchitecture).Trim()
        }
        cpu = [ordered]@{
            name                = ([string]$cpu.Name).Trim()
            cores               = [int]$cpu.NumberOfCores
            logical_processors  = [int]$cpu.NumberOfLogicalProcessors
            max_clock_mhz       = [int]$cpu.MaxClockSpeed
        }
        igpu = $selectedGpu
        gpus = @($gpuList)
        memory = [ordered]@{
            total_mb                = $totalRamMb
            dimm_count              = $dimmCount
            dimms                   = @($dimms)
            flex_mode               = $flexMode
            memory_topology         = $memoryTopology
            dual_channel_ceiling_mb = $dualChannelCeilingMb
        }
        monitor = [ordered]@{
            width           = $monitorWidth
            height          = $monitorHeight
            refresh_rate_hz = $monitorHz
        }
        power = $power
    }

    $result | ConvertTo-Json -Depth 8
} catch {
    $errObj = [ordered]@{
        ok    = $false
        error = $_.Exception.Message
    }
    $errObj | ConvertTo-Json -Depth 4
    exit 1
}
