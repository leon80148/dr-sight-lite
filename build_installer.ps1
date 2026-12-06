<#
.SYNOPSIS
  Build a completely self-contained Windows Setup.exe installer and Portable ZIP for Dr Sight Lite.
  Target PCs require ZERO Python, ZERO CUDA, and ZERO internet access.
#>
param(
    [switch]$SkipZip
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$stageDir = Join-Path $PSScriptRoot 'build_stage\DrSightLite'
$cacheDir = Join-Path $PSScriptRoot 'build_cache'
$distDir = Join-Path $PSScriptRoot 'dist'
$pyZip = Join-Path $cacheDir 'python-3.11.9-embed-amd64.zip'

New-Item -ItemType Directory -Path $cacheDir, $distDir -Force | Out-Null

if (-not (Test-Path -LiteralPath $pyZip)) {
    Write-Host '[1/5] Downloading official Python 3.11.9 Windows embeddable package...'
    Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' -OutFile $pyZip
}

Write-Host '[2/5] Preparing clean staging directory...'
if (Test-Path -LiteralPath $stageDir) { Remove-Item -LiteralPath $stageDir -Recurse -Force }
$pyDir = Join-Path $stageDir 'python'
New-Item -ItemType Directory -Path $pyDir, (Join-Path $pyDir 'Lib\site-packages') -Force | Out-Null
Expand-Archive -Path $pyZip -DestinationPath $pyDir -Force

# Configure embeddable python._pth so both app root (..) and Lib\site-packages are importable
@(
    'python311.zip'
    '.'
    '..'
    'Lib\site-packages'
    'import site'
) | Set-Content -LiteralPath (Join-Path $pyDir 'python311._pth') -Encoding ascii

Write-Host '[3/5] Installing pure-CPU dependencies into embedded Python...'
$sitePkg = Join-Path $pyDir 'Lib\site-packages'
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --target $sitePkg --python-version 3.11 --python-platform x86_64-pc-windows-msvc -r requirements.txt
} else {
    throw 'uv is required to cross-populate embedded Python site-packages cleanly.'
}
if ($LASTEXITCODE -ne 0) { throw 'Failed to populate embedded site-packages.' }

Write-Host '[4/5] Copying application code, ONNX models, docs, and self-contained launchers...'
foreach ($dirName in @('sight', 'assets', 'models\onnx')) {
    $src = Join-Path $PSScriptRoot $dirName
    $dst = Join-Path $stageDir $dirName
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    Copy-Item -Path (Join-Path $src '*') -Destination $dst -Recurse -Force
}
# Remove __pycache__ from staged sight/
Get-ChildItem -Path $stageDir -Directory -Recurse -Filter '__pycache__' | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

New-Item -ItemType Directory -Path (Join-Path $stageDir 'scripts') -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'scripts\export_report.py') -Destination (Join-Path $stageDir 'scripts\') -Force
foreach ($fn in @('app.py', 'README.md', 'MODEL_CARD.md', 'LICENSE')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $fn) -Destination $stageDir -Force
}

# Write self-contained PowerShell & silent VBS launchers (no console popup, uses embedded python\python.exe)
@'
param(
    [switch]$Lan,
    [int]$Port = 8765,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$py = Join-Path $PSScriptRoot 'python\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw 'Embedded Python runtime not found.' }

$env:SIGHT_PORT = "$Port"
$env:SIGHT_HOST = if ($Lan) { '0.0.0.0' } else { '127.0.0.1' }
$healthUrl = "http://127.0.0.1:$Port/health"

try {
    $existing = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
    if ($existing.status -eq 'ok') {
        if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
        return
    }
} catch {}

New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'runtime') -Force | Out-Null
$proc = Start-Process -FilePath $py -ArgumentList @('-X', 'utf8', 'app.py') `
    -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $PSScriptRoot 'runtime\server.out.log') `
    -RedirectStandardError (Join-Path $PSScriptRoot 'runtime\server.err.log')
$proc.Id | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime\server.pid') -Encoding ascii

for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $h = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        if ($h.status -eq 'ok') { break }
    } catch {}
}
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
'@ | Set-Content -LiteralPath (Join-Path $stageDir 'DrSightLite.ps1') -Encoding UTF8

@'
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pidFile = Join-Path $PSScriptRoot 'runtime\server.pid'
if (Test-Path -LiteralPath $pidFile) {
    $targetPid = (Get-Content -LiteralPath $pidFile -Raw).Trim()
    if ($targetPid -match '^\d+$') {
        & taskkill /PID $targetPid /T /F 2>$null | Out-Null
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
}
'@ | Set-Content -LiteralPath (Join-Path $stageDir 'Stop_DrSightLite.ps1') -Encoding UTF8

@'
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\DrSightLite.ps1""", 0, False
'@ | Set-Content -LiteralPath (Join-Path $stageDir 'Launch_DrSightLite.vbs') -Encoding ASCII

@'
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\DrSightLite.ps1"" -Lan", 0, False
'@ | Set-Content -LiteralPath (Join-Path $stageDir 'Launch_DrSightLite_LAN.vbs') -Encoding ASCII

@'
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\Stop_DrSightLite.ps1""", 0, True
MsgBox "Dr Sight Lite｜糖眼醫助 已停止執行。", 64, "Dr Sight Lite｜糖眼醫助"
'@ | Set-Content -LiteralPath (Join-Path $stageDir 'Stop_DrSightLite.vbs') -Encoding Unicode

@'
@echo off
wscript.exe "%~dp0Launch_DrSightLite.vbs"
'@ | Set-Content -LiteralPath (Join-Path $stageDir '啟動_DrSightLite.bat') -Encoding ASCII

@'
@echo off
wscript.exe "%~dp0Stop_DrSightLite.vbs"
'@ | Set-Content -LiteralPath (Join-Path $stageDir '停止_DrSightLite.bat') -Encoding ASCII

# Smoke-test the staged self-contained embedded Python BEFORE packaging!
Write-Host '[4.5/5] Verifying self-contained embedded Python end-to-end...'
$stagedPy = Join-Path $pyDir 'python.exe'
& $stagedPy -X utf8 -c @"
import sys, pathlib
from sight.onnx_engine import onnx_status
from sight.analysis import analyze
st = onnx_status()
assert st['full_ready'], f'Missing ONNX models: {st}'
demo = pathlib.Path(r'$stageDir') / 'assets' / 'demo_fundus.png'
res, out_dir = analyze(demo.read_bytes(), demo.name, eye='右眼 OD', analysis_mode='onnx')
assert res['interpretation']['status'] == 'complete'
assert (out_dir / 'report.pdf').exists()
import shutil
shutil.rmtree(out_dir, ignore_errors=True)
print('STAGED EMBEDDED SELF-TEST PASSED! seconds=', res['seconds'], 'impression=', res['interpretation']['impression'])
"@
if ($LASTEXITCODE -ne 0) { throw 'Staged embedded Python smoke test FAILED!' }
# Clean outputs/ and runtime/ created during self-test so installer is spotless
Remove-Item -LiteralPath (Join-Path $stageDir 'outputs'), (Join-Path $stageDir 'runtime') -Recurse -Force -ErrorAction SilentlyContinue

Write-Host '[5/5] Compiling Windows Installer (Inno Setup) ...'
$isccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe'
)
$iscc = $isccCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup ISCC.exe not found!' }
& $iscc (Join-Path $PSScriptRoot 'installer\DrSightLite.iss')
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup compilation failed!' }

if (-not $SkipZip) {
    $zipPath = Join-Path $distDir 'DrSightLite-1.0.0-Windows-Portable.zip'
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Write-Host 'Creating Portable ZIP bundle...'
    Compress-Archive -Path $stageDir -DestinationPath $zipPath -CompressionLevel Optimal
}

Write-Host ''
Write-Host '=== BUILD COMPLETE ===' -ForegroundColor Green
Get-ChildItem -LiteralPath $distDir | Select-Object Name, @{n='MB';e={[math]::Round($_.Length/1MB, 1)}} | Format-Table -AutoSize
