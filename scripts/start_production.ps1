$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$created = $false
$mutex = New-Object Threading.Mutex($true, 'Local\Drover-V2-Production-Supervisor', [ref]$created)
if (-not $created) {
    $mutex.Dispose()
    exit 0
}

function Load-DotEnv([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    Get-Content -LiteralPath $path -Encoding UTF8 | ForEach-Object {
        $line = $_.Trim()
        if ($line -eq '' -or $line.StartsWith('#')) { return }
        $idx = $line.IndexOf('=')
        if ($idx -le 0) { return }
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if ($k -ne '') {
            [Environment]::SetEnvironmentVariable($k, $v, 'Process')
        }
    }
}

try {
    Load-DotEnv (Join-Path $root '.env.production')
    if (-not $env:DROVER_COLLECTORS_CONFIG) { $env:DROVER_COLLECTORS_CONFIG = Join-Path $root 'collectors.json' }
    if (-not $env:DROVER_COLLECTORS_DIR) { $env:DROVER_COLLECTORS_DIR = Join-Path $root 'collectors' }
    Set-Location $root

    while (-not (Test-Path (Join-Path $root '.stopped'))) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $outLog = Join-Path $logDir "droverd-$stamp.log"
        $errLog = Join-Path $logDir "droverd-$stamp.err.log"
        & (Join-Path $root 'bin\droverd.exe') -listen '127.0.0.1:3020' -db (Join-Path $root 'drover.db') 1>> $outLog 2>> $errLog
        Start-Sleep -Seconds 3
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
