[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [int]$OrchestratorPid,

    [Parameter(Mandatory = $true)]
    [string]$SnapshotPath,

    [Parameter(Mandatory = $true)]
    [string]$RepoRoot,

    [Parameter(Mandatory = $false)]
    [int]$PollIntervalMs = 500
)

$ErrorActionPreference = 'SilentlyContinue'

$stateDir = Split-Path -Path $SnapshotPath -Parent
if (-not (Test-Path $stateDir)) {
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
}
$logPath = Join-Path $stateDir 'watchdog.log'

function Write-WatchdogLog {
    param([string]$Message)
    $ts = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')
    Add-Content -Path $logPath -Value "[$ts] $Message"
}

Write-WatchdogLog "Watchdog iniciado para PID=$OrchestratorPid snapshot=$SnapshotPath"

while ($true) {
    $proc = Get-Process -Id $OrchestratorPid -ErrorAction SilentlyContinue
    if ($null -eq $proc) {
        break
    }
    Start-Sleep -Milliseconds $PollIntervalMs
}

if (-not (Test-Path $SnapshotPath)) {
    Write-WatchdogLog "PID=$OrchestratorPid finalizo y no existe snapshot pendiente. Saliendo."
    exit 0
}

try {
    $raw = Get-Content -Path $SnapshotPath -Raw -Encoding UTF8
    $snap = $raw | ConvertFrom-Json
    if ($null -ne $snap -and $snap.status -eq 'ACTIVE') {
        Write-WatchdogLog "Snapshot sigue ACTIVE tras muerte de PID=$OrchestratorPid. Ejecutando restore automatico."
        $srcPath = Join-Path $RepoRoot 'src'
        if ([string]::IsNullOrWhiteSpace($env:PYTHONPATH)) {
            $env:PYTHONPATH = $srcPath
        } else {
            $env:PYTHONPATH = "$srcPath;$env:PYTHONPATH"
        }
        & python -m igpu_forge restore --quiet 2>&1 | Out-Null
        Write-WatchdogLog "Restore automatico finalizado con ExitCode=$LASTEXITCODE."
    } else {
        Write-WatchdogLog "Snapshot en estado '$($snap.status)'. No se requiere accion."
    }
} catch {
    Write-WatchdogLog "Error en watchdog: $($_.Exception.Message)"
}

exit 0
