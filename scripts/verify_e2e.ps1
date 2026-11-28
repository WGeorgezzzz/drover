[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$env:PATH="D:\Tools\go\bin;$env:PATH"
$env:CGO_ENABLED='0'
$env:PYTHONUTF8='1'
$root=Split-Path -Parent $PSScriptRoot
Push-Location $root
function Run-Step([string]$name,[scriptblock]$command) {
    Write-Host "Running $name"
    & $command 2>&1 | Tee-Object -FilePath (Join-Path $root "verification/$name.log")
    if ($LASTEXITCODE -ne 0) { throw "$name exited $LASTEXITCODE" }
}
try {
    New-Item -ItemType Directory -Force verification | Out-Null
    Run-Step 'build' { & "$PSScriptRoot/build.ps1" }
    Run-Step 'go-test' { go test -count=1 -v ./... }
    Run-Step 'collectors' { python -m unittest discover -v -s collectors -p 'test_*.py' }
    Push-Location web
    try {
        Run-Step 'typecheck' { npm run typecheck }
        Run-Step 'frontend-test' { npm test }
        Run-Step 'live' { node tests/live.mjs }
    } finally { Pop-Location }
    foreach ($name in 'agents','agents-workspace','inbox','board','tasks','research','fleet') {
        $image = [IO.File]::ReadAllBytes((Join-Path $root "verification/screenshots/$name.png"))
        if ([BitConverter]::ToString($image,16,8) -ne '00-00-05-A0-00-00-03-C0') { throw "$name must be 1440 x 960" }
    }
    Write-Host "All mandatory checks passed."
} finally { Pop-Location }

