$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$created = $false
$mutex = New-Object Threading.Mutex($true, 'Local\Drover-Paseo-Daemon-Supervisor', [ref]$created)
if (-not $created) {
    $mutex.Dispose()
    exit 0
}

try {
    $node = (Get-Command node -ErrorAction SilentlyContinue).Source
    if (-not $node) { $node = 'C:\Program Files\nodejs\node.exe' }
    $script = Join-Path $env:APPDATA 'npm\node_modules\@getpaseo\cli\bin\paseo'
    while (-not (Test-Path (Join-Path $root '.stopped'))) {
        if ((Test-Path -LiteralPath $node) -and (Test-Path -LiteralPath $script)) {
            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $outLog = Join-Path $logDir "paseo-$stamp.log"
            $errLog = Join-Path $logDir "paseo-$stamp.err.log"
            & $node --disable-warning=DEP0040 $script daemon run 1>> $outLog 2>> $errLog
        }
        Start-Sleep -Seconds 3
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
