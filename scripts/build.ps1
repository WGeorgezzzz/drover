[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$env:PATH = "D:\Tools\go\bin;$env:PATH"
$env:CGO_ENABLED = '0'
$root = Split-Path -Parent $PSScriptRoot
function Check([string]$step) { if ($LASTEXITCODE -ne 0) { throw "$step exited $LASTEXITCODE" } }
Push-Location $root
$previousOS,$previousArch = $env:GOOS,$env:GOARCH
try {
    New-Item -ItemType Directory -Force bin | Out-Null
    Push-Location web
    try {
        if (-not (Test-Path node_modules/.bin/vite.cmd)) { npm ci --no-audit --no-fund; Check 'npm ci' }
        npm run build
        Check 'npm run build'
    } finally { Pop-Location }
    $env:GOOS='windows'
    $env:GOARCH='amd64'
    foreach ($app in 'droverd','drover','drover-hostd') {
        go build -trimpath -o "bin/$app.exe" "./cmd/$app"
        Check "build $app"
    }
    $env:GOOS='linux'
    go build -trimpath -o bin/drover-hostd-linux-amd64 ./cmd/drover-hostd
    Check 'cross-compile Linux hostd'
    foreach ($file in Get-ChildItem bin/droverd.exe,bin/drover.exe,bin/drover-hostd.exe,bin/drover-hostd-linux-amd64) {
        $buildInfo = go version -m $file.FullName
        Check "inspect $($file.Name)"
        $target = if ($file.Extension -eq '.exe') { 'windows' } else { 'linux' }
        foreach ($setting in 'CGO_ENABLED=0',"GOOS=$target",'GOARCH=amd64') {
            if (-not ($buildInfo -match [regex]::Escape($setting))) { throw "$($file.Name) missing $setting" }
        }
        Write-Output "$($file.Name) $target/amd64 CGO_ENABLED=0 $($file.Length) bytes"
    }
    Get-Item bin/droverd.exe,bin/drover.exe,bin/drover-hostd.exe,bin/drover-hostd-linux-amd64 | Select-Object Name,Length
} finally {
    $env:GOOS,$env:GOARCH=$previousOS,$previousArch
    Pop-Location
}

