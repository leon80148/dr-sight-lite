param(
    [switch]$Lan,
    [int]$Port = 8765,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw '尚未安裝環境，請先雙擊 install.bat 或執行 .\install.ps1。'
}

$env:SIGHT_PORT = "$Port"
if ($Lan) {
    $env:SIGHT_HOST = '0.0.0.0'
} elseif (-not $env:SIGHT_HOST) {
    $env:SIGHT_HOST = '127.0.0.1'
}

$healthUrl = "http://127.0.0.1:$Port/health"
try {
    $existing = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
    if ($existing.status -eq 'ok') {
        Write-Host "Dr Sight Lite 已在執行中：http://127.0.0.1:$Port" -ForegroundColor Green
        if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
        return
    }
} catch {}

New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'runtime') -Force | Out-Null
$proc = Start-Process -FilePath $venvPython -ArgumentList @('-X', 'utf8', 'app.py') `
    -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $PSScriptRoot 'runtime\server.out.log') `
    -RedirectStandardError (Join-Path $PSScriptRoot 'runtime\server.err.log')
$proc.Id | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime\server.pid') -Encoding ascii

Write-Host "Dr Sight Lite 啟動中 (PID $($proc.Id))..."
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $h = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        if ($h.status -eq 'ok') { break }
    } catch {}
}

Write-Host "本機網址：http://127.0.0.1:$Port" -ForegroundColor Green
if ($env:SIGHT_HOST -eq '0.0.0.0') {
    $lanAddrs = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' }
    foreach ($a in $lanAddrs) {
        Write-Host "區網網址：http://$($a.IPAddress):$Port" -ForegroundColor Cyan
    }
}
Write-Host '停止服務請執行 .\stop.ps1'
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
