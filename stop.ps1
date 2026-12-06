$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pidFile = Join-Path $PSScriptRoot 'runtime\server.pid'
if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host '找不到執行中的 Dr Sight Lite 程序。'
    return
}
$targetPid = (Get-Content -LiteralPath $pidFile -Raw).Trim()
if ($targetPid -match '^\d+$') {
    & taskkill /PID $targetPid /T /F 2>$null | Out-Null
    Write-Host "已停止 Dr Sight Lite (PID $targetPid)。"
}
Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
