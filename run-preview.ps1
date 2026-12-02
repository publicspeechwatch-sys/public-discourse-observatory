$ErrorActionPreference = 'Stop'
$projectDir = $PSScriptRoot
$bundledPython = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
if (Test-Path -LiteralPath $bundledPython) {
    $pythonExe = $bundledPython
} else {
    $pythonExe = (Get-Command python -ErrorAction Stop).Source
}
Push-Location -LiteralPath $projectDir
try {
    if (-not (Test-Path -LiteralPath (Join-Path $projectDir 'dist\index.html'))) {
        & $pythonExe -X utf8 -m observatory build
        if ($LASTEXITCODE -ne 0) { throw 'Site build failed' }
    }
    Write-Host 'Preview: http://127.0.0.1:8765/ (Ctrl+C stops the server)'
    & $pythonExe -X utf8 -m http.server 8765 --bind 127.0.0.1 --directory dist
} finally {
    Pop-Location
}
