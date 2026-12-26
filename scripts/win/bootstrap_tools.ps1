[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$RepoRoot = '',

    [Parameter(Mandatory = $false)]
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
}

$vendorDir = Join-Path $RepoRoot 'vendor'
$magpieDir = Join-Path $vendorDir 'magpie'
$presentmonDir = Join-Path $vendorDir 'presentmon'
$manifestPath = Join-Path $vendorDir 'manifest.json'

$magpieUrl = 'https://github.com/Blinue/Magpie/releases/download/v0.13.0/Magpie-v0.13.0-x64.zip'
$presentmonUrl = 'https://github.com/GameTechDev/PresentMon/releases/download/v2.6.1/PresentMon-2.6.1-x64.exe'

$presentmonExe = Join-Path $presentmonDir 'PresentMon-2.6.1-x64.exe'

function Find-MagpieExe {
    param([string]$RootDir)
    if (-not (Test-Path $RootDir)) { return $null }
    $direct = Join-Path $RootDir 'Magpie.exe'
    if (Test-Path $direct) { return $direct }
    $found = @(Get-ChildItem -Path $RootDir -Filter 'Magpie.exe' -Recurse -ErrorAction SilentlyContinue)
    if ($found.Count -gt 0) { return $found[0].FullName }
    return $null
}

function Get-FileSha256 {
    param([string]$Path)
    return (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

try {
    New-Item -ItemType Directory -Path $vendorDir -Force | Out-Null
    New-Item -ItemType Directory -Path $magpieDir -Force | Out-Null
    New-Item -ItemType Directory -Path $presentmonDir -Force | Out-Null

    $existingManifest = $null
    if (Test-Path $manifestPath) {
        try {
            $existingManifest = (Get-Content -Path $manifestPath -Raw -Encoding UTF8) | ConvertFrom-Json
        } catch {
            $existingManifest = $null
        }
    }

    $magpieStatus = 'downloaded'
    $magpieExe = Find-MagpieExe -RootDir $magpieDir
    $needMagpie = $true

    if (-not $Force -and $null -ne $magpieExe -and $null -ne $existingManifest -and $null -ne $existingManifest.magpie) {
        $curHash = Get-FileSha256 -Path $magpieExe
        if ($curHash -eq $existingManifest.magpie.sha256) {
            $needMagpie = $false
            $magpieStatus = 'up_to_date'
        }
    }

    if ($needMagpie) {
        $zipTemp = Join-Path $vendorDir 'Magpie-v0.13.0-x64.zip'
        Invoke-WebRequest -Uri $magpieUrl -OutFile $zipTemp -UseBasicParsing
        Get-ChildItem -Path $magpieDir -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Expand-Archive -Path $zipTemp -DestinationPath $magpieDir -Force
        Remove-Item -Path $zipTemp -Force -ErrorAction SilentlyContinue
        $magpieExe = Find-MagpieExe -RootDir $magpieDir
        if ($null -eq $magpieExe) {
            throw 'Magpie.exe no encontrado tras extraer el archivo zip.'
        }
        $magpieHome = Split-Path -Path $magpieExe -Parent
        $portableMarker = Join-Path $magpieHome 'portable'
        if (-not (Test-Path $portableMarker)) {
            New-Item -ItemType File -Path $portableMarker -Force | Out-Null
        }
    }

    $presentmonStatus = 'downloaded'
    $needPresentMon = $true

    if (-not $Force -and (Test-Path $presentmonExe) -and $null -ne $existingManifest -and $null -ne $existingManifest.presentmon) {
        $curPmHash = Get-FileSha256 -Path $presentmonExe
        if ($curPmHash -eq $existingManifest.presentmon.sha256) {
            $needPresentMon = $false
            $presentmonStatus = 'up_to_date'
        }
    }

    if ($needPresentMon) {
        Invoke-WebRequest -Uri $presentmonUrl -OutFile $presentmonExe -UseBasicParsing
        if (-not (Test-Path $presentmonExe)) {
            throw 'PresentMon-2.6.1-x64.exe no se descargo correctamente.'
        }
    }

    $magpieHash = Get-FileSha256 -Path $magpieExe
    $presentmonHash = Get-FileSha256 -Path $presentmonExe

    $manifest = [ordered]@{
        updated_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        magpie     = [ordered]@{
            version = '0.13.0'
            url     = $magpieUrl
            path    = $magpieExe
            sha256  = $magpieHash
            status  = $magpieStatus
        }
        presentmon = [ordered]@{
            version = '2.6.1'
            url     = $presentmonUrl
            path    = $presentmonExe
            sha256  = $presentmonHash
            status  = $presentmonStatus
        }
    }

    $manifestJson = $manifest | ConvertTo-Json -Depth 6
    Set-Content -Path $manifestPath -Value $manifestJson -Encoding UTF8

    $result = [ordered]@{
        ok            = $true
        manifest_path = $manifestPath
        magpie        = $manifest.magpie
        presentmon    = $manifest.presentmon
    }
    $result | ConvertTo-Json -Depth 6
    exit 0
} catch {
    $errObj = [ordered]@{
        ok    = $false
        error = $_.Exception.Message
    }
    $errObj | ConvertTo-Json -Depth 4
    exit 1
}
