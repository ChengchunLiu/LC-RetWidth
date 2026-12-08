param(
    [string]$Python = 'D:\Anaconda\envs\SFC\python.exe',
    [ValidateRange(1, 65535)][int]$Port = 8515
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Python executable not found: $Python"
}

Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -m streamlit run (Join-Path $PSScriptRoot 'app.py') --server.port $Port
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
