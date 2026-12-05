$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$created = $false
$mutex = New-Object Threading.Mutex($true, 'Local\Drover-Contabo-Edge-Push', [ref]$created)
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

$sshProc = $null
$localPort = 18098
$tunnelSpec = "127.0.0.1:${localPort}:172.29.250.1:18097"

function Stop-DroverTunnel([object]$proc, [string]$spec) {
    if ($proc) {
        try {
            $children = Get-CimInstance Win32_Process -Filter ("ParentProcessId = " + $proc.Id) -ErrorAction SilentlyContinue
            foreach ($ch in $children) {
                Stop-Process -Id $ch.ProcessId -Force -ErrorAction SilentlyContinue
            }
        } catch {}
        try {
            if (-not $proc.HasExited) {
                & taskkill.exe /F /T /PID $proc.Id 2>$null | Out-Null
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }
    try {
        $leaked = Get-CimInstance Win32_Process -Filter "Name = 'ssh.exe'" -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and $_.CommandLine.Contains($spec)
        }
        foreach ($p in $leaked) {
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        }
    } catch {}
}

try {
    Load-DotEnv (Join-Path $root '.env.production')
    $logFile = Join-Path $logDir 'edge-push.log'
    $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $remote = $env:DROVER_REMOTE_SSH
    if (-not $remote) {
        Add-Content -Path $logFile -Value "[$stamp] SKIP: DROVER_REMOTE_SSH not configured"
        exit 0
    }

    # Clean up any stale tunnel left over from a previous interrupted run (safe under mutex)
    Stop-DroverTunnel $null $tunnelSpec

    # 1. Sync AGENTS.md, PROJECT_INDEX.md, and _docs/ops_rules.md cleanly to Contabo ~/embodied/
    $wsRootEarly = Split-Path -Parent $root
    $agentsFile = if ($env:DROVER_AGENTS_MD) { $env:DROVER_AGENTS_MD } else { Join-Path $wsRootEarly 'AGENTS.md' }
    if (Test-Path -LiteralPath $agentsFile) {
        & scp -q -o BatchMode=yes -o ConnectTimeout=8 $agentsFile "${remote}:/home/drover/embodied/AGENTS.md" 2>$null
    }
    $indexFile = Join-Path $wsRootEarly 'PROJECT_INDEX.md'
    if (Test-Path -LiteralPath $indexFile) {
        & scp -q -o BatchMode=yes -o ConnectTimeout=8 $indexFile "${remote}:/home/drover/embodied/PROJECT_INDEX.md" 2>$null
    }
    $opsRules = Join-Path $wsRootEarly '_docs\ops_rules.md'
    if (Test-Path -LiteralPath $opsRules) {
        & ssh -o BatchMode=yes -o ConnectTimeout=8 $remote "mkdir -p /home/drover/embodied/_docs && chown drover:drover /home/drover/embodied/_docs" 2>$null
        & scp -q -o BatchMode=yes -o ConnectTimeout=8 $opsRules "${remote}:/home/drover/embodied/_docs/ops_rules.md" 2>$null
    }
    & ssh -o BatchMode=yes -o ConnectTimeout=8 $remote "chown drover:drover /home/drover/embodied/AGENTS.md /home/drover/embodied/PROJECT_INDEX.md /home/drover/embodied/_docs/ops_rules.md 2>/dev/null || true" 2>$null

    # 2. Open short-lived encrypted SSH tunnel via headless conhost.exe
    $sshExe = (Get-Command ssh -ErrorAction SilentlyContinue).Source
    if (-not $sshExe) { $sshExe = 'C:\Windows\System32\OpenSSH\ssh.exe' }
    $sshProc = Start-Process -FilePath 'C:\Windows\System32\conhost.exe' -ArgumentList @(
        '--headless', $sshExe,
        '-N', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
        '-L', $tunnelSpec,
        $remote
    ) -PassThru

    # Wait up to 6s for tunnel port to open
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 200
        try {
            $c = New-Object Net.Sockets.TcpClient
            $c.Connect('127.0.0.1', $localPort)
            $c.Close()
            $ready = $true
            break
        } catch {}
    }
    if (-not $ready) {
        Add-Content -Path $logFile -Value "[$stamp] ERROR: SSH tunnel to $remote did not open"
        exit 1
    }

    $addr = "http://127.0.0.1:${localPort}"
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $py) { $py = 'python' }
    $ihRoot = if ($env:DROVER_INFOHUB_ROOT) { $env:DROVER_INFOHUB_ROOT } else { Join-Path (Split-Path -Parent $root) 'info-hub' }
    $ihPy = Join-Path $ihRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $ihPy)) { $ihPy = $py }

    # 3. Thin Windows transport: push ONLY incremental WeChat messages + local AI conversation digests
    #    + newly run local ablation results directly into Contabo primary, plus local Minutes/Cockpit/Quotas.
    $wsRoot = Split-Path -Parent $root
    $campDir = Join-Path $wsRoot 'docs\research_campaigns'
    $outW = & $ihPy (Join-Path $root 'collectors\wechat_edge_push.py') --remote $remote --infohub-root $ihRoot 2>&1 | Out-String
    $outLearn = & $ihPy (Join-Path $root 'collectors\learn_wechat_sync.py') --addr $addr --infohub-root $ihRoot 2>&1 | Out-String
    $outAI = & $py (Join-Path $root 'collectors\local_ai_edge_push.py') --remote $remote 2>&1 | Out-String
    $outRes = & $py (Join-Path $root 'collectors\research_sync.py') --addr $addr --scan-root $wsRoot --campaigns-dir $campDir 2>&1 | Out-String
    $out1 = & $py (Join-Path $root 'collectors\infohub_sync.py') --addr $addr --hub-db (Join-Path $root 'logs\_skip_local_hub.db') 2>&1 | Out-String
    $out2 = & $py (Join-Path $root 'collectors\cockpit_sync.py') --addr $addr 2>&1 | Out-String
    $outColab = & $py (Join-Path $root 'collectors\gpu_collect.py') --addr $addr --colab-only 2>&1 | Out-String
    $out3 = & $py (Join-Path $root 'collectors\quota_collect.py') --addr $addr 2>&1 | Out-String
    $outHealth = & $py (Join-Path $root 'collectors\sync_health_check.py') --remote $remote --notify 2>&1 | Out-String
    Add-Content -Path $logFile -Value ("[$stamp] OK wechat=" + ($outW.Trim() -replace "`r?`n", ' ') + " | learn=" + ($outLearn.Trim() -replace "`r?`n", ' ') + " | local_ai=" + ($outAI.Trim() -replace "`r?`n", ' ') + " | research=" + ($outRes.Trim() -replace "`r?`n", ' ') + " | minutes=" + ($out1.Trim() -replace "`r?`n", ' ') + " | cockpit=" + ($out2.Trim() -replace "`r?`n", ' ') + " | colab=" + ($outColab.Trim() -replace "`r?`n", ' ') + " | quota=" + ($out3.Trim() -replace "`r?`n", ' ') + " | health=" + ($outHealth.Trim() -replace "`r?`n", ' '))
} finally {
    Stop-DroverTunnel $sshProc $tunnelSpec
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
