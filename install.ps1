$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

Write-Host '=== Dr Sight Lite 純 CPU 輕量版安裝程式 ===' -ForegroundColor Cyan

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Write-Host '[1/3] 使用 uv 建立 Python 3.11 獨立虛擬環境...'
        uv venv .venv --python 3.11
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        Write-Host '[1/3] 使用 Python 建立獨立虛擬環境...'
        py -3.11 -m venv .venv
    } else {
        python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw '無法建立虛擬環境，請先安裝 Python 3.10~3.12 或 uv。' }
}

Write-Host '[2/3] 安裝純 CPU 輕量套件（免裝 PyTorch 與 CUDA，約 1 分鐘）...'
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python $venvPython -r requirements.txt
    uv pip install --python $venvPython --no-deps -e .
} else {
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r requirements.txt
    & $venvPython -m pip install --no-deps -e .
}
if ($LASTEXITCODE -ne 0) { throw '套件安裝失敗。' }

Write-Host '[3/3] 檢查 ONNX 模型檔...'
$required = @('lesions_seg.onnx', 'anatomy_loc.onnx', 'dr_grader.onnx', 'multidisease.onnx')
$missing = @()
foreach ($f in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot "models\onnx\$f"))) {
        $missing += $f
    }
}
if ($missing.Count -gt 0) {
    Write-Host "偵測到缺少以下 ONNX 模型檔：$($missing -join ', ')" -ForegroundColor Yellow
    Write-Host '正在自動從 Hugging Face (leon80148/dr-sight-lite-onnx) 下載模型權重（合計約 425 MB）...' -ForegroundColor Cyan
    & $venvPython -X utf8 (Join-Path $PSScriptRoot 'scripts\download_models.py')
    if ($LASTEXITCODE -ne 0) {
        Write-Host '自動下載未完成，請稍後手動執行 .venv\Scripts\python.exe scripts\download_models.py' -ForegroundColor Yellow
    } else {
        Write-Host '全部 4 顆 ONNX 模型下載完成！' -ForegroundColor Green
    }
} else {
    Write-Host '全部 4 顆 ONNX 模型已就緒！' -ForegroundColor Green
}

Write-Host ''
Write-Host '安裝完成！請執行 start.bat 或 .\start.ps1 啟動服務。' -ForegroundColor Green
